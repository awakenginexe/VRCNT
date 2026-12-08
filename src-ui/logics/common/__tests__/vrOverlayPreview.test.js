import assert from "node:assert/strict";
import test from "node:test";

import {
    createVrOverlayPreviewStyle,
    selectVrOverlayPreviewEntries,
} from "../vrOverlayPreview.js";

const log = (id, category, original, translations = []) => ({
    id,
    category,
    created_at: `12:0${id}`,
    messages: {
        original: { message: original },
        translations: translations.map((message) => ({ message })),
    },
});

const logs = [
    log(1, "received", "hola", ["hello"]),
    log(2, "sent", "good night", ["おやすみ"]),
    log(3, "received", "como estas", ["how are you"]),
    log(4, "sent", "fine"),
];

const ids = (entries) => entries.map((entry) => entry.id);

test("multiple lines shows the last three sent and received messages, oldest first", () => {
    const entries = selectVrOverlayPreviewEntries(logs, { mode: "large" });

    assert.deepEqual(ids(entries), [2, 3, 4]);
    assert.deepEqual(entries.map((entry) => entry.direction), ["send", "receive", "send"]);
    assert.deepEqual(entries[0], {
        id: 2,
        direction: "send",
        time: "12:02",
        original: "good night",
        translations: ["おやすみ"],
    });
});

test("newest first puts the latest message on top of the multiple-lines overlay", () => {
    assert.deepEqual(ids(selectVrOverlayPreviewEntries(logs, { mode: "large", newestFirst: true })), [4, 3, 2]);
});

test("single line shows only the last received message", () => {
    assert.deepEqual(ids(selectVrOverlayPreviewEntries(logs, { mode: "small" })), [3]);
});

test("show only received keeps sent messages off the multiple-lines overlay", () => {
    assert.deepEqual(ids(selectVrOverlayPreviewEntries(logs, { mode: "large", receivedOnly: true })), [1, 3]);
});

test("show only translated hides originals and skips messages without a translation", () => {
    const entries = selectVrOverlayPreviewEntries(logs, { mode: "large", translationsOnly: true });

    assert.deepEqual(ids(entries), [1, 2, 3]);
    assert.ok(entries.every((entry) => entry.original === ""));
});

test("system messages and empty logs never reach the VR overlay", () => {
    assert.deepEqual(selectVrOverlayPreviewEntries([log(1, "system", "Ready")], { mode: "large" }), []);
    assert.deepEqual(selectVrOverlayPreviewEntries(undefined, { mode: "small" }), []);
});

test("preview takes its proportions from the overlay canvas size", () => {
    assert.deepEqual(createVrOverlayPreviewStyle({ canvas_width: 2000, canvas_height: 400 }), {
        "--vr-canvas-width": 2000,
        "--vr-aspect": "2000 / 400",
    });
    // Auto height: the panel grows with its text, as the rendered image does.
    assert.deepEqual(createVrOverlayPreviewStyle({ canvas_width: 3940, canvas_height: 0 }), {
        "--vr-canvas-width": 3940,
        "--vr-aspect": "auto",
    });
});
