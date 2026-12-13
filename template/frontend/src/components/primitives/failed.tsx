import { failureText } from "@/api/failure-text";
import { CRITICAL_SURFACE } from "@/components/primitives/critical-surface";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

type Props = { error: Error; tryAgain?: () => void; className?: string };

export function Failed({ error, tryAgain, className }: Props) {
  const text = failureText(error);
  if (tryAgain === undefined) {
    return (
      <p role="alert" className={cn("failure wrap-anywhere", className)}>
        {text}
      </p>
    );
  }
  return (
    <div
      role="alert"
      className={cn(CRITICAL_SURFACE, "flex flex-wrap items-center gap-2 p-3", className)}
    >
      <p className="failure min-w-0 wrap-anywhere">{text}</p>
      <Button type="button" variant="outline" onClick={() => tryAgain()}>
        Try again
      </Button>
    </div>
  );
}
