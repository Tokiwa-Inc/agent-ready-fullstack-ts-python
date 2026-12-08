import { ApiError, Unreached } from "@/api/client";
import { Button } from "@/components/ui/button";

const UNREACHED = "The service cannot be reached";
const UNEXPLAINED = "Something went wrong";

function saidOf(error: Error): string {
  if (error instanceof ApiError && error.said !== null) return error.said;
  return error instanceof Unreached ? UNREACHED : UNEXPLAINED;
}

export function Failed({ error, tryAgain }: { error: Error; tryAgain?: () => void }) {
  return (
    <div role="alert" className="flex items-center gap-2">
      <p className="failure">{saidOf(error)}</p>
      {tryAgain === undefined ? null : (
        <Button variant="outline" onClick={() => tryAgain()}>
          Try again
        </Button>
      )}
    </div>
  );
}
