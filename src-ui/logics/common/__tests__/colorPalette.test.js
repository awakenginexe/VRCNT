import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";

import {
    APP_COLOR_PALETTE_DEFAULTS,
    APP_COLOR_ROLE_GROUPS,
    DEFAULT_OVERLAY_COLOR_PALETTE,
    deriveOverlayColorPalette,
    getAppCssVariables,
    getOverlayCssVariables,
    OVERLAY_COLOR_ROLE_GROUPS,
    getContrastRatio,
    normalizeColorPalette,
    normalizeHexColor,
} from "../colorPalette.js";

test("normalizes shorthand hex values and fills every app role", () => {
    const palette = normalizeColorPalette(
        { primary: "#abc" },
        APP_COLOR_PALETTE_DEFAULTS,
    );

    assert.equal(palette.primary, "#AABBCC");
    assert.equal(palette.canvas, APP_COLOR_PALETTE_DEFAULTS.canvas);
    assert.equal(Object.keys(palette).length, Object.keys(APP_COLOR_PALETTE_DEFAULTS).length);
});

test("invalid or unknown role values fall back to safe defaults", () => {
    const palette = normalizeColorPalette(
        { primary: "not-a-color", unknown: "#123456" },
        APP_COLOR_PALETTE_DEFAULTS,
    );

    assert.equal(palette.primary, APP_COLOR_PALETTE_DEFAULTS.primary);
    assert.equal(Object.hasOwn(palette, "unknown"), false);
    assert.equal(normalizeHexColor("#12"), null);
});

test("CSS variables expose the editable semantic app roles", () => {
    const variables = getAppCssVariables({
        ...APP_COLOR_PALETTE_DEFAULTS,
        primary: "#123456",
    });

    assert.equal(variables["--accent_color"], "#123456");
    assert.equal(variables["--accent_color_rgb"], "18, 52, 86");
    assert.equal(variables["--palette_text_color"], APP_COLOR_PALETTE_DEFAULTS.text);
});

test("contrast ratio remains useful for editor warnings", () => {
    assert.equal(getContrastRatio("#FFFFFF", "#000000"), 21);
    assert.equal(getContrastRatio(
        DEFAULT_OVERLAY_COLOR_PALETTE.text,
        DEFAULT_OVERLAY_COLOR_PALETTE.background,
    ) > 4.5, true);
});

test("default muted and subtle text meet 4.5:1 on every default surface", () => {
    for (const role of ["textMuted", "textSubtle"]) {
        for (const surface of ["surface1", "surface2", "surface3"]) {
            const ratio = getContrastRatio(
                APP_COLOR_PALETTE_DEFAULTS[role],
                APP_COLOR_PALETTE_DEFAULTS[surface],
            );
            assert.ok(ratio >= 4.5, `${role} on ${surface}: ${ratio}`);
        }
    }
});

test("variables.css defaults match the JS palette defaults", () => {
    const css = readFileSync(
        new URL("../../../views/app/_index_css/variables.css", import.meta.url),
        "utf8",
    );
    for (const [role, value] of Object.entries(APP_COLOR_PALETTE_DEFAULTS)) {
        const snake = role.replace(/[A-Z]/g, (c) => `_${c.toLowerCase()}`)
            .replace(/(\D)(\d)/g, "$1_$2");
        const re = new RegExp(`--palette_${snake}_color:\\s*${value}\\b`, "i");
        assert.match(css, re, role);
    }
});

test("app defaults are the OLED palette with fixed role colors", () => {
    assert.equal(APP_COLOR_PALETTE_DEFAULTS.canvas, "#000000");
    assert.equal(APP_COLOR_PALETTE_DEFAULTS.surface1, "#0A0A0B");
    assert.equal(APP_COLOR_PALETTE_DEFAULTS.sent, "#38BDF8");
    assert.equal(APP_COLOR_PALETTE_DEFAULTS.received, "#A78BFA");
    assert.equal(APP_COLOR_PALETTE_DEFAULTS.translation, "#34D399");
});

test("only the accent role is editable in the app palette", () => {
    assert.deepEqual(APP_COLOR_ROLE_GROUPS.flatMap((group) => group.roles), ["primary"]);
});

test("getAppCssVariables ignores saved non-accent roles", () => {
    const variables = getAppCssVariables({ primary: "#FF0000", canvas: "#123456", textMuted: "#000000", received: "#000000" });
    assert.equal(variables["--accent_color"], "#FF0000");
    assert.equal(variables["--palette_secondary_color"], "#FF0000");
    assert.equal(variables["--palette_gradient_start_color"], "#FF0000");
    assert.equal(variables["--palette_gradient_end_color"], "#FF0000");
    assert.equal(variables["--palette_focus_color"], "#FF0000");
    assert.equal(variables["--palette_canvas_color"], "#000000");
    assert.equal(variables["--palette_text_muted_color"], APP_COLOR_PALETTE_DEFAULTS.textMuted);
    assert.equal(variables["--palette_received_color"], "#A78BFA");
});

test("the overlay is matte black with four user colors", () => {
    assert.deepEqual(OVERLAY_COLOR_ROLE_GROUPS.flatMap((group) => group.roles), ["background", "text", "sent", "received"]);
    assert.equal(DEFAULT_OVERLAY_COLOR_PALETTE.background, "#000000");
    assert.equal(DEFAULT_OVERLAY_COLOR_PALETTE.text, "#F4F4F5");
    assert.equal(DEFAULT_OVERLAY_COLOR_PALETTE.sent, "#38BDF8");
    assert.equal(DEFAULT_OVERLAY_COLOR_PALETTE.received, "#A78BFA");
    assert.equal(DEFAULT_OVERLAY_COLOR_PALETTE.border, "#2A2A2E");
    assert.equal(DEFAULT_OVERLAY_COLOR_PALETTE.panel, "#000000");
});

test("old neon overlay defaults read as the new matte ones", () => {
    const palette = deriveOverlayColorPalette({ text: "#f4f7fa", sent: "#00E5FF", received: "#E680DC", primary: "#00E5FF", border: "#00E5FF" });
    assert.deepEqual(palette, { ...DEFAULT_OVERLAY_COLOR_PALETTE });
});

test("chosen overlay colors stay, and the derived roles follow them", () => {
    const palette = deriveOverlayColorPalette({ background: "#FFFFFF", text: "#111111", sent: "#123456", primary: "#FF00FF", panel: "#FF00FF" });
    assert.equal(palette.background, "#FFFFFF");
    assert.equal(palette.panel, "#FFFFFF");
    assert.equal(palette.sent, "#123456");
    assert.equal(palette.info, "#123456");
    assert.equal(palette.primary, "#111111");
    assert.equal(palette.translation, "#111111");
    assert.equal(palette.received, DEFAULT_OVERLAY_COLOR_PALETTE.received);
    assert.equal(getOverlayCssVariables({ primary: "#FF00FF" })["--overlay_primary_color"], DEFAULT_OVERLAY_COLOR_PALETTE.text);
});
