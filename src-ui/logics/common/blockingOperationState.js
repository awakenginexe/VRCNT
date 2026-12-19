export const WARM_OPERATION_MS = 5_000;
export const LONG_OPERATION_MS = 30_000;

export const isPageBlockingOperation = ({ isBlocking, operation }) => (
    isBlocking === true
    && operation?.id === "startup"
    && operation?.terminalError !== true
);

export const isInitializationTerminal = (initStatus) => (
    initStatus?.phase === "done" && initStatus?.visible === false
);

const FAILED_MAIN_FUNCTION_BY_ENDPOINT = new Map([
    ["/set/enable/translation", "translation"],
    ["/set/disable/translation", "translation"],
    ["/run/enable_translation", "translation"],
    ["/set/enable/transcription_send", "transcription_send"],
    ["/set/disable/transcription_send", "transcription_send"],
    ["/run/enable_transcription_send", "transcription_send"],
    ["/set/enable/transcription_receive", "transcription_receive"],
    ["/set/disable/transcription_receive", "transcription_receive"],
    ["/run/enable_transcription_receive", "transcription_receive"],
]);

const FAILED_MAIN_FUNCTION_BY_ERROR_CODE = new Map([
    ["TRANSLATION_VRAM_ENABLE", "translation"],
    ["TRANSLATION_DISABLED_VRAM", "translation"],
    ["DEVICE_NO_MIC", "transcription_send"],
    ["TRANSCRIPTION_VRAM_MIC", "transcription_send"],
    ["TRANSCRIPTION_SEND_DISABLED_VRAM", "transcription_send"],
    ["DEVICE_NO_SPEAKER", "transcription_receive"],
    ["TRANSCRIPTION_VRAM_SPEAKER", "transcription_receive"],
    ["TRANSCRIPTION_RECEIVE_DISABLED_VRAM", "transcription_receive"],
]);

export const getBlockingOperationCandidate = ({
    isBackendReady,
    initStatus,
    initProgress,
}) => {
    if (initStatus?.phase === "error") {
        return {
            id: "startup",
            titleKey: "blocking_operation.startup_failed",
            phase: initStatus.message ?? "",
            detail: initStatus.detail ?? "",
            phaseKey: initStatus.message_key ?? "",
            detailKey: initStatus.detail_key ?? "",
            delayMs: 0,
            terminalError: true,
            progress: { kind: "error" },
        };
    }

    if (isBackendReady !== true || !isInitializationTerminal(initStatus)) {
        return {
            id: "startup",
            titleKey: "blocking_operation.startup_operation",
            phase: initStatus?.message ?? "",
            detail: initStatus?.detail ?? "",
            phaseKey: initStatus?.message_key ?? "",
            detailKey: initStatus?.detail_key ?? "",
            delayMs: 0,
            progress: {
                kind: "determinate",
                value: Math.max(0, initProgress),
                max: 4,
            },
        };
    }

    // Main-function activations report progress on their own row instead.
    return null;
};

export const getMainFunctionPendingCopyKey = (
    operationId,
    elapsedMs,
    previousState = false,
) => {
    const phase = elapsedMs >= LONG_OPERATION_MS
        ? "long"
        : elapsedMs >= WARM_OPERATION_MS ? "warm" : "start";
    const direction = previousState ? "stop_" : "";
    return `main_page.main_function_pending.${operationId}_${direction}${phase}`;
};

export const resolveFailedMainFunction = ({ endpoint, errorCode }) => (
    FAILED_MAIN_FUNCTION_BY_ENDPOINT.get(endpoint)
    ?? FAILED_MAIN_FUNCTION_BY_ERROR_CODE.get(errorCode)
    ?? null
);

export const readBooleanBackendResult = (result) => {
    if (typeof result === "boolean") return result;
    if (result && typeof result === "object" && typeof result.data === "boolean") {
        return result.data;
    }
    return undefined;
};
