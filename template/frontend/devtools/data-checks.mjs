import { balanced } from "./scan.mjs";

const EFFECT = /\buse(?:Layout)?Effect\s*\(/g;
const DATA_WORK = /\bawait\b|\.then\s*\(|\bfetch\s*\(/;
const EFFECT_HINT =
  "data belongs in a TanStack Query hook; an effect that fetches misses the cache, the loading and error states, and the handlers the tests run against";

const MUTATION_START = /\b(?:mutate|mutateAsync)\s*\(/;
const LISTENS = /\baddEventListener\s*\(/;
const EFFECT_MUTATION_HINT =
  "an effect that writes is the client answering its own render; start the mutation from the person's action, or register a listener for that action in the effect";

const SYNTHETIC_INPUT = /\.click\s*\(|\brequestSubmit\s*\(|\bdispatchEvent\s*\(/;
const EFFECT_INPUT_HINT =
  "an effect that clicks, submits or dispatches an event fakes a person's input, which src/query-client.ts counts as an outside cause; do the work the input would start, from a real outside cause";

const INVALIDATION = /\.(?:invalidateQueries|refetchQueries|resetQueries)\s*\(/g;
const INVALIDATOR = /(?:^|\/)src\/query-client\.ts$/;
const INVALIDATION_HINT =
  "a read starts from an outside cause, and a call here can be the client answering its own cache; name the keys in a mutation's meta.invalidates";

const SERVER_EVENT = /\binvalidate(?:Sources)?ForServerEvent\b/g;
const STREAM = /(?:^|\/)src\/(?:streams\/|query-client\.ts$)/;
const SERVER_EVENT_HINT =
  "only a stream hears a server event; put the code that receives the stream under src/streams/, and call invalidateForServerEvent or invalidateSourcesForServerEvent there";

const ERROR_MESSAGE =
  /\b(?:\w*(?:[eE]rror|[fF]ailure|[rR]eason)|[fF]ailed\w*|err|e|refused|broke|unread)(?:\s+as\s+\w+\))?[?!]?\.message\b/g;
const ERROR_MESSAGE_HINT =
  "an error's message is written for the person who reads the code, and names its parts; use Failed for an alert or failureText for a message inside another control";

function effectsWhoseBody(code, work) {
  return [...code.matchAll(EFFECT)].filter((match) =>
    work.test(balanced(code, match.index + match[0].length - 1, ")")),
  );
}

function called(match) {
  return match[0].replace(/\s*\($/, "");
}

function effectData(_file, code) {
  return effectsWhoseBody(code, DATA_WORK).map((match) => ({
    index: match.index,
    text: "useEffect",
  }));
}

function effectMutations(_file, code) {
  return effectsWhoseBody(code, MUTATION_START)
    .filter((match) => !LISTENS.test(balanced(code, match.index + match[0].length - 1, ")")))
    .map((match) => ({ index: match.index, text: called(match) }));
}

function effectInputs(_file, code) {
  return effectsWhoseBody(code, SYNTHETIC_INPUT).map((match) => ({
    index: match.index,
    text: called(match),
  }));
}

function invalidations(file, code) {
  if (INVALIDATOR.test(file)) return [];
  return [...code.matchAll(INVALIDATION)].map((match) => ({
    index: match.index,
    text: called(match).slice(1),
  }));
}

function serverEvents(file, code) {
  if (STREAM.test(file)) return [];
  return [...code.matchAll(SERVER_EVENT)].map((match) => ({ index: match.index, text: match[0] }));
}

function errorMessages(file, code) {
  if (!(/\.tsx$/.test(file) || /(?:^|\/)components\//.test(file))) return [];
  return [...code.matchAll(ERROR_MESSAGE)].map((match) => ({
    index: match.index,
    text: match[0],
  }));
}

export const DATA_CHECKS = [
  { name: "effect-data", hint: EFFECT_HINT, find: effectData },
  { name: "effect-mutation", hint: EFFECT_MUTATION_HINT, find: effectMutations },
  { name: "effect-input", hint: EFFECT_INPUT_HINT, find: effectInputs },
  { name: "query-invalidation", hint: INVALIDATION_HINT, find: invalidations },
  { name: "server-event-outside-a-stream", hint: SERVER_EVENT_HINT, find: serverEvents },
  { name: "error-message-on-a-screen", hint: ERROR_MESSAGE_HINT, find: errorMessages },
];
