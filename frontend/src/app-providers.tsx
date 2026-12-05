import { type ReactNode, useState } from "react";
import { createMapReplica, ReplicaProvider } from "@/replica/replica-provider";
import { followChanges } from "@/streams/follow";

export function AppProviders({ children }: { children: ReactNode }) {
  const [held] = useState(() => createMapReplica(followChanges));
  return <ReplicaProvider held={held}>{children}</ReplicaProvider>;
}
