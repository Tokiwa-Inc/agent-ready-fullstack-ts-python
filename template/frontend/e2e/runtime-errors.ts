import type { ClientEvent } from "../src/api/types";

export type TextMatcher = string | RegExp | ((text: string) => boolean);

export type TextAllowance =
  | TextMatcher
  | { readonly matches: TextMatcher; readonly count?: number };

export type ClientEventFields = {
  readonly kind?: ClientEvent["kind"];
  readonly route?: string | null;
  readonly error?: string;
  readonly status?: number | null;
  readonly request_id?: string | null;
};

export type ClientEventAllowance =
  | ((event: ClientEvent) => boolean)
  | (ClientEventFields & { readonly count?: number })
  | { readonly matches: (event: ClientEvent) => boolean; readonly count?: number };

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
  remaining: number;
};

const CLIENT_EVENT_KEYS = ["kind", "route", "error", "status", "request_id"] as const;

function validatedCount(count: number | undefined): number {
  if (count === undefined) {
    return 1;
  }
  if (!Number.isInteger(count) || count < 1) {
    throw new Error("Allowance count must be a positive integer");
  }
  return count;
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

function compileTextRule(rule: TextAllowance): CompiledRule<string> {
  if (typeof rule === "object" && rule !== null && !(rule instanceof RegExp)) {
    return { matches: compileTextMatcher(rule.matches), remaining: validatedCount(rule.count) };
  }
  return { matches: compileTextMatcher(rule), remaining: 1 };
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

function compileClientEventRule(rule: ClientEventAllowance): CompiledRule<ClientEvent> {
  if (typeof rule === "function") {
    return { matches: rule, remaining: 1 };
  }
  if ("matches" in rule) {
    if (typeof rule.matches !== "function") {
      throw new Error("Client event allowance matches must be a function");
    }
    const extraField = CLIENT_EVENT_KEYS.find(
      (key) => rule[key as keyof typeof rule] !== undefined,
    );
    if (extraField !== undefined) {
      throw new Error("Client event allowance cannot combine matches with field keys");
    }
    return { matches: rule.matches, remaining: validatedCount(rule.count) };
  }
  return { matches: compileClientEventFields(rule), remaining: validatedCount(rule.count) };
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

function unmatched<T>(recorded: readonly T[], rules: readonly CompiledRule<T>[]): T[] {
  const active = rules.map((rule) => ({ matches: rule.matches, remaining: rule.remaining }));
  return recorded.filter((entry) => {
    const matched = active.find((rule) => rule.remaining > 0 && rule.matches(entry));
    if (matched === undefined) {
      return true;
    }
    matched.remaining -= 1;
    return false;
  });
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

  unexpected(): UnexpectedRuntimeErrors {
    return {
      pageErrors: unmatched(this.pageErrors, this.pageErrorRules),
      consoleErrors: unmatched(this.consoleErrors, this.consoleErrorRules),
      clientEvents: unmatched(this.clientEvents, this.clientEventRules),
    };
  }

  assertClean(): void {
    const found = this.unexpected();
    const lines = [
      ...found.pageErrors.map((entry) => `- pageerror: ${entry}`),
      ...found.consoleErrors.map((entry) => `- console.error: ${entry}`),
      ...found.clientEvents.map((entry) => `- client event: ${JSON.stringify(entry)}`),
    ];
    if (lines.length === 0) {
      return;
    }
    throw new Error(
      `Unexpected runtime errors during the spec:\n${lines.join("\n")}\n` +
        "Fix the error. If the spec provokes it on purpose, allow that narrow error with allowClientErrors(page, ...).",
    );
  }
}
