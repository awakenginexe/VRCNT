import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "../../../..");
const readSource = (relativePath) => readFileSync(path.join(root, relativePath), "utf8");

const listFiles = (dir, pattern) => readdirSync(path.join(root, dir), { withFileTypes: true, recursive: true })
    .filter((entry) => entry.isFile() && pattern.test(entry.name))
    .map((entry) => path.relative(root, path.join(entry.parentPath ?? entry.path, entry.name)).replaceAll("\\", "/"));

const stylesheets = listFiles("src-ui/views", /\.(s?css)$/);
const variables = readSource("src-ui/views/app/_index_css/variables.css");
const rootBlock = variables.slice(variables.indexOf(":root {"), variables.indexOf("\n}", variables.indexOf(":root {")));
const token = (name) => rootBlock.match(new RegExp(name + String.raw`:\s*([^;]+);`))?.[1]?.trim();

test("no stylesheet under src-ui/views uses backdrop-filter", () => {
    assert.ok(stylesheets.length > 100, "expected to scan the whole view tree");
    const offenders = stylesheets.filter((file) => /backdrop-filter/.test(readSource(file)));
    assert.deepEqual(offenders, []);
});

test("liquid_glass mixin emits no blur, sheen or shadow", () => {
    const mixins = readSource("src-ui/views/common_css/mixins.scss");
    const body = mixins.slice(mixins.indexOf("@mixin liquid_glass"));
    assert.match(body, /@mixin liquid_glass\(\$level:\s*panel,\s*\$outer_shadow:\s*true\)/);
    for (const needle of ["backdrop-filter", "--lg_sheen", "--lg_blur", "box-shadow"]) {
        assert.ok(!body.includes(needle), `mixin still uses ${needle}`);
    }
});

test("canvas token is true black", () => {
    assert.equal(token("--palette_canvas_color"), "#000000");
});

test("glow, sheen and elevation tokens are off", () => {
    for (const name of ["--lg_sheen", "--lg_highlight", "--lg_edge_shadow", "--glow_shadow", "--shadow_card", "--shadow_soft", "--filter_accent_glow", "--bg_radial_gradient"]) {
        assert.equal(token(name), "none", name);
    }
});

test("surfaces carry no accent tint", () => {
    for (const name of ["--surface_1_color", "--surface_2_color", "--surface_3_color"]) {
        assert.doesNotMatch(token(name), /accent/, name);
    }
});

// The desktop overlay window shares root.css; painting the page black would hide the game behind it.
const pageStaysTransparent = (rootCss) => /html,\s*body\s*\{[^}]*background:\s*transparent;[^}]*background-color:\s*transparent;/.test(rootCss)
    && !/(^|\n)\s*(html|body)[^{]*\{[^}]*background(-color)?:\s*(?!transparent\b)[^;\s][^;]*;/.test(rootCss.replace(/@media[^{]*\{[\s\S]*?\n\}/g, ""));

test("the black canvas stays inside the app so the desktop overlay stays see-through", () => {
    assert.ok(pageStaysTransparent(readSource("src-ui/views/app/_index_css/root.css")));
    assert.ok(!pageStaysTransparent("html, body {\n    background: var(--canvas_color);\n    background-color: var(--canvas_color);\n}"));
    assert.match(readSource("src-ui/views/app/App.module.scss"), /background:\s*var\(--canvas_color\)/);
    assert.match(readSource("src-ui/views/app/desktop_overlay/DesktopOverlayApp.module.scss"), /^[^{]+\{\s*background:\s*transparent !important;/);
});

test("App renders no refraction filter", () => {
    assert.doesNotMatch(readSource("src-ui/views/app/App.jsx"), /lg-refract/);
});

const sources = [...listFiles("src-ui", /\.(jsx?|s?css)$/).filter((file) => !file.includes("__tests__")), "index.html"];

test("wallpaper system is gone", () => {
    const offenders = sources.filter((file) => /useCustomBackground|BackgroundWallpaperController|--app-bg-image|default_background/.test(readSource(file)));
    assert.deepEqual(offenders, []);
    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        assert.doesNotMatch(readSource(`locales/${locale}.yml`), /wallpaper/i, locale);
    }
});

test("startup drops the stored wallpaper", () => {
    assert.match(readSource("src-ui/views/app/App.jsx"), /"vrcnt_wallpaper_custom_v1"/);
});

test("performance mode is gone", () => {
    // App.jsx keeps the retired "enable_performance_mode" key only to delete it.
    const offenders = sources.filter((file) => /(?<!enable_)performance_mode|PerformanceMode/.test(readSource(file)));
    assert.deepEqual(offenders, []);
    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        assert.doesNotMatch(readSource(`locales/${locale}.yml`), /performance_mode/, locale);
    }
});

test("startup drops the stored performance mode flag", () => {
    assert.match(readSource("src-ui/views/app/App.jsx"), /RETIRED_STORAGE_KEYS = \[[^\]]*"enable_performance_mode"/);
});

// Gradients that carry information stay: color picker planes, range fills with hard stops,
// the indeterminate progress sweep and the sidebar's scroll fade.
const isFunctionalGradient = (file, declaration, before) => file.endsWith("color_picker/ColorPicker.module.scss")
    || declaration.includes("--range-progress")
    || /\.is_indeterminate \.progress_fill\s*\{\s*$/.test(before)
    || file.endsWith("open_settings/OpenSettings.module.scss");

test("no stylesheet paints a decorative gradient", () => {
    const offenders = [];
    for (const file of stylesheets) {
        const source = readSource(file);
        for (const match of source.matchAll(/[\w-]+:[^;{}]*gradient\([^;{}]*;/g)) {
            if (!isFunctionalGradient(file, match[0], source.slice(0, match.index))) offenders.push(`${file}: ${match[0].slice(0, 60)}`);
        }
    }
    assert.deepEqual(offenders, []);
    assert.doesNotMatch(token("--accent_gradient"), /gradient/);
});

test("no stylesheet uses text-shadow, drop-shadow glows or uppercase eyebrows", () => {
    // The overlay studio previews the user's VR text outline, which is a text-shadow by design.
    const offenders = stylesheets.filter((file) => /text-shadow(?!:\s*var\(--vr-text-outline)|drop-shadow|text-transform:\s*uppercase/.test(readSource(file)));
    assert.deepEqual(offenders, []);
});

test("no stylesheet hard-codes the old sky accent or indigo", () => {
    const offenders = stylesheets
        .filter((file) => !file.endsWith("_index_css/variables.css"))
        .filter((file) => /#38bdf8|56,\s*189,\s*248|#6366f1|99,\s*102,\s*241/i.test(readSource(file)));
    assert.deepEqual(offenders, []);
});

// Only spread rings survive (focus rings and inset borders): no offset, no blur.
const stripFunctions = (value) => {
    let previous;
    do { previous = value; value = value.replace(/[\w-]+\([^()]*\)/g, " "); } while (value !== previous);
    return value;
};
const splitTopLevel = (value) => {
    const parts = [];
    let depth = 0;
    let current = "";
    for (const char of value) {
        if (char === "(") depth += 1;
        if (char === ")") depth -= 1;
        if (char === "," && depth === 0) {
            parts.push(current);
            current = "";
        } else {
            current += char;
        }
    }
    return [...parts, current];
};
const liftedShadows = (source) => [...source.matchAll(/box-shadow:\s*([^;{}]+);/g)]
    .flatMap((match) => splitTopLevel(match[1]))
    .map((part) => stripFunctions(part).replace(/#[0-9a-f]{3,8}\b|\binset\b|\b(none|transparent|currentColor|white|black)\b/gi, "").trim())
    .filter((part) => {
        const [x = "0", y = "0", blur = "0"] = part.match(/-?[\d.]+/g) ?? [];
        return [x, y, blur].some((length) => Number.parseFloat(length) !== 0);
    });

test("no stylesheet lifts or glows with box-shadow", () => {
    const offenders = stylesheets
        .map((file) => [file, liftedShadows(readSource(file))])
        .filter(([, shadows]) => shadows.length > 0)
        .map(([file, shadows]) => `${file}: ${shadows[0]}`);
    assert.deepEqual(offenders, []);
});
