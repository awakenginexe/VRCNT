import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { PAGE_ORDER, pageKeyFor, slideDirection } from "../../pageSlide.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const mainPage = path.resolve(here, "../..");
const read = (...parts) => fs.readFileSync(path.join(mainPage, ...parts), "utf8");

test("page order follows the top tabs", () => {
    const navigation = read("main_section", "live_weave_navigation", "LiveWeaveNavigation.jsx");
    const start = navigation.indexOf("const NAVIGATION_ITEMS = [");
    const ids = [...navigation.slice(start, navigation.indexOf("];", start)).matchAll(/\{ id: "([a-z_]+)"/g)].map(([, id]) => id);
    assert.deepEqual(PAGE_ORDER, ids);
});

test("a page slides in from the side of the tab it came from", () => {
    assert.equal(slideDirection("live", "osc"), "forward");
    assert.equal(slideDirection("osc", "settings"), "forward");
    assert.equal(slideDirection("customize", "models"), "back");
    assert.equal(slideDirection("translation_models", "live"), "back");
});

test("no slide when the page does not change place", () => {
    assert.equal(slideDirection("live", "live"), null);
    assert.equal(slideDirection("engines", "models"), null);
    assert.equal(slideDirection("setup", "live"), null);
    assert.equal(slideDirection("live", undefined), null);
});

test("routes that show the same page keep it mounted", () => {
    assert.equal(pageKeyFor("engines"), pageKeyFor("models"));
    assert.equal(pageKeyFor("settings"), pageKeyFor("live"));
    assert.equal(pageKeyFor(undefined), pageKeyFor("live"));
    assert.notEqual(pageKeyFor("osc"), pageKeyFor("overlay"));
});

test("MainPage slides each page in and honors reduced motion", () => {
    const jsx = read("MainPage.jsx");
    assert.match(jsx, /key=\{pageKeyFor\(route\)\}/);
    assert.match(jsx, /data-slide=\{slide \?\? undefined\}/);
    const styles = read("MainPage.module.scss");
    // The page's first child is its TopBar; it stays still while the rest slides.
    assert.match(styles, /&\[data-slide="forward"\] > \* > :not\(:first-child\)\s*\{\s*animation:\s*page_in_from_right var\(--motion_slow\)/);
    assert.match(styles, /&\[data-slide="back"\] > \* > :not\(:first-child\)\s*\{\s*animation:\s*page_in_from_left var\(--motion_slow\)/);
    assert.match(styles, /@keyframes page_in_from_right\s*\{\s*from\s*\{[^}]*translateX\(/);
    assert.match(styles, /@media \(prefers-reduced-motion: reduce\)\s*\{\s*\.route_view\[data-slide\] > \* > \*\s*\{\s*animation: none;/);
});

test("every page puts the shared TopBar first, so the header does not slide", () => {
    for (const page of [
        "main_section/MainSection.jsx", "models/ModelsHub.jsx", "translation_models/TranslationModelsHub.jsx",
        "overlay_studio/OverlayStudio.jsx", "osc_studio/OscStudio.jsx", "color_customization/ColorCustomization.jsx",
        "guided_setup/GuidedSetup.jsx", "engines/EnginesWorkspace.jsx",
    ]) {
        assert.match(read(...page.split("/")), /return \(\s*<div className=\{styles\.\w+\}>\s*<TopBar \/>/, page);
    }
});

test("Settings, the last tab, slides in from the right", () => {
    const config = fs.readFileSync(path.join(mainPage, "..", "config_page", "ConfigPage.module.scss"), "utf8");
    assert.match(config, /@keyframes open_settings\s*\{\s*from\s*\{[^}]*transform:\s*translateX\(\d/);
});
