import type { ClientEvent } from "../src/api/types";

export type TextMatcher = string | RegExp | ((text: string) => boolean);

export type AllowedCount = number | "every";

export type TextAllowance =
  | TextMatcher
  | { readonly matches: TextMatcher; readonly count?: AllowedCount };

export type ClientEventFields = {
  readonly kind?: ClientEvent["kind"];
  readonly route?: string | null;
  readonly error?: string;
  readonly status?: number | null;
  readonly request_id?: string | null;
};

export type ClientEventAllowance =
  | ((event: ClientEvent) => boolean)
  | (ClientEventFields & { readonly count?: AllowedCount })
  | { readonly matches: (event: ClientEvent) => boolean; readonly count?: AllowedCount };

export type AllowedClientErrors = {
  readonly pageErrors?: readonly TextAllowance[];
  readonly consoleErrors?: readonly TextAllowance[];
  readonly clientEvents?: readonly ClientEventAllowance[];
};

export type UnexpectedRuntimeErrors = {
  readonly pageErrors: readonly string[];
  readonly consoleErrors: readonly string[];
  readonly clientEvents: readonly ClientEvent[];
};

type CompiledRule<T> = {
  readonly matches: (value: T) => boolean;
  readonly describes: string;
  readonly mustMatch: boolean;
  remaining: number;
};

const CLIENT_EVENT_KEYS = ["kind", "route", "error", "status", "request_id"] as const;

function validatedCount(count: AllowedCount | undefined): number {
  if (count === undefined) {
    return 1;
  }
  if (count === "every") {
    return Number.POSITIVE_INFINITY;
  }
  if (!Number.isInteger(count) || count < 1) {
    throw new Error('Allowance count must be a positive integer or "every"');
  }
  return count;
}

function rule<T>(
  matches: (value: T) => boolean,
  describes: string,
  count: AllowedCount | undefined,
): CompiledRule<T> {
  return { matches, describes, mustMatch: count === "every", remaining: validatedCount(count) };
}

function compileTextMatcher(matcher: TextMatcher): (text: string) => boolean {
  if (typeof matcher === "string") {
    if (matcher === "") {
      throw new Error("String allowance matcher must not be empty");
    }
    return (text) => text.includes(matcher);
  }
  if (matcher instanceof RegExp) {
    if (matcher.global || matcher.sticky) {
      throw new Error("RegExp allowance matcher must not set the global or sticky flag");
    }
    return (text) => matcher.test(text);
  }
  if (typeof matcher !== "function") {
    throw new Error("Allowance matcher must be a string, RegExp, or function");
  }
  return matcher;
}

function compileTextRule(allowance: TextAllowance): CompiledRule<string> {
  if (typeof allowance === "object" && allowance !== null && !(allowance instanceof RegExp)) {
    return rule(compileTextMatcher(allowance.matches), String(allowance.matches), allowance.count);
  }
  return rule(compileTextMatcher(allowance), String(allowance), undefined);
}

function compileClientEventFields(fields: ClientEventFields): (event: ClientEvent) => boolean {
  const checks = CLIENT_EVENT_KEYS.flatMap((key) =>
    fields[key] === undefined ? [] : [(event: ClientEvent) => event[key] === fields[key]],
  );
  if (checks.length === 0) {
    throw new Error("A client event allowance must name at least one field");
  }
  return (event) => checks.every((check) => check(event));
}

function compileClientEventRule(allowance: ClientEventAllowance): CompiledRule<ClientEvent> {
  if (typeof allowance === "function") {
    return rule(allowance, "a client event matcher", undefined);
  }
  if ("matches" in allowance) {
    if (typeof allowance.matches !== "function") {
      throw new Error("Client event allowance matches must be a function");
    }
    const extraField = CLIENT_EVENT_KEYS.find(
      (key) => allowance[key as keyof typeof allowance] !== undefined,
    );
    if (extraField !== undefined) {
      throw new Error("Client event allowance cannot combine matches with field keys");
    }
    return rule(allowance.matches, "a client event matcher", allowance.count);
  }
  return rule(compileClientEventFields(allowance), JSON.stringify(allowance), allowance.count);
}

function formatPageError(error: Error): string {
  if (error.message === "") {
    return error.name;
  }
  if (error.message.startsWith(`${error.name}:`)) {
    return error.message;
  }
  return `${error.name}: ${error.message}`;
}

type Settled<T> = { readonly unexpected: T[]; readonly neverSeen: string[] };

function settle<T>(recorded: readonly T[], rules: readonly CompiledRule<T>[]): Settled<T> {
  const active = rules.map((one) => ({ ...one, seen: 0 }));
  const unexpected = recorded.filter((entry) => {
    const matched = active.find((one) => one.remaining > 0 && one.matches(entry));
    if (matched === undefined) {
      return true;
    }
    matched.remaining -= 1;
    matched.seen += 1;
    return false;
  });
  const neverSeen = active
    .filter((one) => one.mustMatch && one.seen === 0)
    .map((one) => one.describes);
  return { unexpected, neverSeen };
}

export class RuntimeErrorGuard {
  private readonly pageErrors: string[] = [];
  private readonly consoleErrors: string[] = [];
  private readonly clientEvents: ClientEvent[] = [];
  private readonly pageErrorRules: CompiledRule<string>[] = [];
  private readonly consoleErrorRules: CompiledRule<string>[] = [];
  private readonly clientEventRules: CompiledRule<ClientEvent>[] = [];

  recordPageError(error: Error): void {
    this.pageErrors.push(formatPageError(error));
  }

  recordConsoleError(text: string): void {
    this.consoleErrors.push(text);
  }

  recordClientEvent(event: ClientEvent): void {
    this.clientEvents.push(event);
  }

  allow(allowed: AllowedClientErrors): void {
    const pageErrors = (allowed.pageErrors ?? []).map(compileTextRule);
    const consoleErrors = (allowed.consoleErrors ?? []).map(compileTextRule);
    const clientEvents = (allowed.clientEvents ?? []).map(compileClientEventRule);
    if (pageErrors.length === 0 && consoleErrors.length === 0 && clientEvents.length === 0) {
      throw new Error("allowClientErrors requires at least one rule");
    }
    this.pageErrorRules.push(...pageErrors);
    this.consoleErrorRules.push(...consoleErrors);
    this.clientEventRules.push(...clientEvents);
  }

  private settled() {
    return {
      pageErrors: settle(this.pageErrors, this.pageErrorRules),
      consoleErrors: settle(this.consoleErrors, this.consoleErrorRules),
      clientEvents: settle(this.clientEvents, this.clientEventRules),
    };
  }

  unexpected(): UnexpectedRuntimeErrors {
    const settled = this.settled();
    return {
      pageErrors: settled.pageErrors.unexpected,
      consoleErrors: settled.consoleErrors.unexpected,
      clientEvents: settled.clientEvents.unexpected,
    };
  }

  neverSeen(): readonly string[] {
    const settled = this.settled();
    return [
      ...settled.pageErrors.neverSeen,
      ...settled.consoleErrors.neverSeen,
      ...settled.clientEvents.neverSeen,
    ];
  }

  assertClean(): void {
    const found = this.unexpected();
    const lines = [
      ...found.pageErrors.map((entry) => `- pageerror: ${entry}`),
      ...found.consoleErrors.map((entry) => `- console.error: ${entry}`),
      ...found.clientEvents.map((entry) => `- client event: ${JSON.stringify(entry)}`),
    ];
    if (lines.length > 0) {
      throw new Error(
        `Unexpected runtime errors during the spec:\n${lines.join("\n")}\n` +
          "Fix the error. If the spec provokes it on purpose, allow that narrow error with allowClientErrors(page, ...).",
      );
    }
    const missing = this.neverSeen();
    if (missing.length > 0) {
      throw new Error(
        `An error the spec allows with count "every" never happened:\n${missing.map((entry) => `- ${entry}`).join("\n")}\n` +
          "Remove the allowance, or fix the spec so that it provokes the error it allows.",
      );
    }
  }
}
