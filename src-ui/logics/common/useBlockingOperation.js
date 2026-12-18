import { useEffect, useRef, useState } from "react";

import { getBlockingOperationCandidate } from "./blockingOperationState.js";
import { useInitProgress } from "./useInitProgress";
import { useInitStatus } from "./useInitStatus";
import { useIsBackendReady } from "./useIsBackendReady";

// Only app startup blocks the page. Main-function activations show progress
// on their own Live row so the rest of the app stays usable.
export const useBlockingOperation = () => {
    const { currentIsBackendReady } = useIsBackendReady();
    const { currentInitStatus } = useInitStatus();
    const { currentInitProgress } = useInitProgress();
    const startedAtRef = useRef(Date.now());
    const [nowMs, setNowMs] = useState(() => Date.now());

    const candidate = getBlockingOperationCandidate({
        isBackendReady: currentIsBackendReady.data,
        initStatus: currentInitStatus.data,
        initProgress: currentInitProgress.data,
    });
    const active = candidate !== null;

    useEffect(() => {
        if (!active) return undefined;
        const timer = setInterval(() => setNowMs(Date.now()), 1_000);
        return () => clearInterval(timer);
    }, [active]);

    return {
        isBlocking: active,
        operation: candidate
            ? { ...candidate, elapsedMs: Math.max(0, nowMs - startedAtRef.current) }
            : null,
    };
};
