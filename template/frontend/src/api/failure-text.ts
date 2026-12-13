import { ApiError, Unreached } from "@/api/client";
import { LocalRefusal } from "@/lib/local-refusal";

export function failureText(error: Error): string {
  if (error instanceof ApiError || error instanceof LocalRefusal) {
    if (error.said !== null && error.said.trim() !== "") return error.said;
  }
  if (error instanceof Unreached) return "The service cannot be reached";
  return "Something went wrong";
}
