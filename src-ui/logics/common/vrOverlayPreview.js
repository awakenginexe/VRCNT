// Mirrors what the backend draws (controller.py + overlay_image.py): the single-line
// overlay shows the last received message, the multiple-lines overlay keeps the last
// three sent and received messages.
const LARGE_LOG_LIMIT = 3;

const toEntry = (log, translationsOnly) => {
    const translations = (log.messages?.translations ?? [])
        .map((translation) => translation?.message)
        .filter(Boolean);
    return {
        id: log.id,
        direction: log.category === "sent" ? "send" : "receive",
        time: log.created_at ?? "",
        original: translationsOnly ? "" : (log.messages?.original?.message ?? ""),
        translations,
    };
};

export const selectVrOverlayPreviewEntries = (messageLogs, {
    mode = "small",
    translationsOnly = false,
    receivedOnly = false,
    newestFirst = false,
} = {}) => {
    const isLarge = mode === "large";
    const entries = (Array.isArray(messageLogs) ? messageLogs : [])
        .filter((log) => log?.category === "received"
            || (isLarge && !receivedOnly && log?.category === "sent"))
        .map((log) => toEntry(log, translationsOnly))
        .filter((entry) => (translationsOnly
            ? entry.translations.length > 0
            : entry.original || entry.translations.length > 0))
        .slice(isLarge ? -LARGE_LOG_LIMIT : -1);
    return isLarge && newestFirst ? entries.reverse() : entries;
};

export const createVrOverlayPreviewStyle = ({ canvas_width, canvas_height }) => ({
    "--vr-canvas-width": canvas_width,
    "--vr-aspect": canvas_height > 0 ? `${canvas_width} / ${canvas_height}` : "auto",
});
