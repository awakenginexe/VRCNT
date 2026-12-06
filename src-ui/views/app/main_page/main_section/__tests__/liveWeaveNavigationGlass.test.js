import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import path from "node:path";

const readSource = (relativePath) => readFileSync(path.resolve(import.meta.dirname, relativePath), "utf8");
const nav = readSource("../live_weave_navigation/LiveWeaveNavigation.jsx");
const styles = readSource("../live_weave_navigation/LiveWeaveNavigation.module.scss");
const app = readSource("../../../App.jsx");
// Top-level rules only (grouped selectors share one rule, so a selector may match several blocks).
const rule = (selector) => [...styles.matchAll(new RegExp("\\n" + selector.replace(".", "\\.") + "\\s*(?:,[^{]*)?\\{([\\s\\S]*?)\\n\\}", "g"))].map((m) => m[1]).join("\n");
const remValue = (block, prop) => Number(block.match(new RegExp("(?:^|[\\s;])" + prop + ":\\s*([\\d.]+)rem"))?.[1]);

test("nav is a row of underline tabs that scrolls instead of clipping", () => {
    const block = rule(".navigation");
    assert.match(block, /overflow-x:\s*auto/);
    assert.doesNotMatch(block, /liquid_glass|border-radius/);
    assert.match(styles, /&\[data-active="true"\]\s*\{[^}]*border-bottom-color:\s*var\(--accent_color\)/);
});

test("nav strip is the flat black canvas with a hairline", () => {
    const block = rule(".container");
    assert.doesNotMatch(block, /backdrop-filter/, "the nav strip stays flat");
    assert.match(block, /background:\s*var\(--canvas_color\)/);
    assert.match(block, /border-bottom:\s*0\.1rem solid var\(--palette_border_color\)/);
});

test("tabs are text-only and readable", () => {
    assert.doesNotMatch(nav, /navigation_icon/);
    assert.doesNotMatch(styles, /navigation_icon/);
    const block = rule(".navigation_item");
    assert.ok(remValue(block, "font-size") >= 1);
    assert.match(block, /border-radius:\s*0/);
    assert.match(block, /color:\s*var\(--dark_(200|150|100)_color\)/);
    assert.doesNotMatch(block, /color:\s*var\(--dark_400_color\)/);
});

test("update and health chips are readable", () => {
    for (const selector of [".update_button", ".session_health"]) {
        const block = rule(selector);
        assert.match(block, /border-radius:\s*var\(--lg_radius_pill\)/);
        assert.ok(remValue(block, "font-size") >= 1);
    }
    assert.ok(remValue(rule(".runtime_badge"), "font-size") >= 0.9);
});

test("the tab row shrinks to its content", () => {
    assert.match(rule(".navigation"), /flex:\s*0\s+1\s+auto/);
    assert.doesNotMatch(styles, /\.navigation\s*\{[^}]*flex:\s*1\s+1/);
});

test("responsive overrides never shrink text below the readable floor", () => {
    const floors = { ".navigation_item": 0.9, ".update_button": 0.9, ".session_health": 0.9, ".runtime_badge": 0.9 };
    const seen = {};
    for (const media of styles.split("@media").slice(1)) {
        for (const [selector, floor] of Object.entries(floors)) {
            const re = new RegExp(String.raw`\s` + selector.replace(".", String.raw`\.`) + String.raw`\s*\{([^}]*)\}`);
            const size = remValue(media.match(re)?.[1] ?? "", "font-size");
            if (Number.isNaN(size)) continue;
            seen[selector] = (seen[selector] ?? 0) + 1;
            assert.ok(size >= floor, selector + " " + size);
        }
    }
    assert.ok(seen[".navigation_item"] >= 3, "expected @media font-size rules for .navigation_item, saw " + JSON.stringify(seen));
});
