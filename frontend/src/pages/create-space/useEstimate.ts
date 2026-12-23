import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";

const POLL_INTERVAL_MS = 2000;

export type EstimateStarter = () => Promise<{ estimate_id: string }>;

// A cancel that fails leaves only a record that expires on the server.
const discardOnServer = (estimateId: string) => void api.cancelEstimate(estimateId).catch(() => {});

/** One pre-analysis estimate: started, polled until it ends, and cancelled unless confirmed. */
export function useEstimate() {
  const [isOpen, setOpen] = useState(false);
  const [estimateId, setEstimateId] = useState<string | null>(null);
  const [startError, setStartError] = useState<unknown>(null);
  const starter = useRef<EstimateStarter>();
  // Tells a start that answers after a cancel or a retry that nobody waits for it.
  const attempt = useRef(0);

  const query = useQuery({
    queryKey: ["estimate", estimateId],
    queryFn: () => api.getEstimate(estimateId!),
    enabled: estimateId !== null,
    refetchInterval: (polled) => (polled.state.data?.state === "running" ? POLL_INTERVAL_MS : false),
  });

  const discard = () => {
    attempt.current += 1;
    if (estimateId) discardOnServer(estimateId);
    setEstimateId(null);
    setStartError(null);
  };

  const run = async () => {
    discard();
    const current = attempt.current;
    try {
      const started = await starter.current!();
      if (current === attempt.current) setEstimateId(started.estimate_id);
      else discardOnServer(started.estimate_id);
    } catch (error) {
      if (current === attempt.current) setStartError(error);
    }
  };

  return {
    isOpen,
    estimateId,
    result: query.data?.state === "succeeded" ? query.data.result : null,
    /** Why there is no result: the request's own error, or the estimate job's message. */
    failure: startError ?? query.error ?? (query.data?.state === "failed" ? new Error(query.data.error ?? "") : null),
    open: (start: EstimateStarter) => {
      starter.current = start;
      setOpen(true);
      void run();
    },
    retry: () => void run(),
    cancel: () => {
      discard();
      setOpen(false);
    },
  };
}

export type Estimate = ReturnType<typeof useEstimate>;
