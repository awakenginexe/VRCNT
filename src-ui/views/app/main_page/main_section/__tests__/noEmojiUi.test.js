import assert from "node:assert/strict";
import test from "node:test";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../../../../../../");
// The play glyph on the session button is a media control symbol, not decoration.
const allowed = new Set(["\u25B6"]);
const emoji = /\p{Extended_Pictographic}|\p{Regional_Indicator}/gu;

const listSources = async (dir) => {
    const entries = await readdir(dir, { withFileTypes: true });
    const files = await Promise.all(entries.map((entry) => {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) return entry.name === "__tests__" ? [] : listSources(full);
        return /\.(jsx?|scss)$/.test(entry.name) ? [full] : [];
    }));
    return files.flat();
};

test("UI source shows no emoji", async () => {
    const hits = [];
    for (const file of await listSources(path.join(root, "src-ui"))) {
        (await readFile(file, "utf8")).split("\n").forEach((line, index) => {
            const found = (line.match(emoji) ?? []).filter((char) => !allowed.has(char));
            if (found.length) hits.push(`${path.relative(root, file)}:${index + 1} ${found.join("")}`);
        });
    }
    assert.deepEqual(hits, []);
});

test("model badges and filters are plain words", async () => {
    const { getModelSuitability, MODEL_FILTER_CATEGORIES } = await import(pathToFileURL(
        path.join(root, "src-ui", "views", "app", "main_page", "engines", "engineModelUtils.js"),
    ).href);

    assert.equal(getModelSuitability("Whisper Chinese", "chinese-belle-large-v3-turbo-int8").badge, "Chinese Specialist");
    assert.equal(getModelSuitability("Whisper Thai", "thai-thonburian-small").badge, "Thai Specialist");
    assert.ok(MODEL_FILTER_CATEGORIES.every((category) => /^[A-Za-z][A-Za-z /-]*$/.test(category.fallback)));
});
