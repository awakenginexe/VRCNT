import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(here, "../../..");
const repoRoot = path.resolve(appRoot, "../../..");
const read = (...parts) => fs.readFileSync(path.join(repoRoot, ...parts), "utf8");

test("the approved shell exposes every top-level destination through one route atom", () => {
    const store = read("src-ui", "logics", "store.js");
    const navigation = read(
        "src-ui", "views", "app", "main_page", "main_section",
        "live_weave_navigation", "LiveWeaveNavigation.jsx",
    );

    assert.match(store, /Atom_ExperienceRoute/);
    assert.match(store, /useStore_ExperienceRoute/);
    assert.match(navigation, /useStore_ExperienceRoute/);
    assert.match(navigation, /aria-current=\{isActive \? "page" : undefined\}/);

    for (const route of [
        "live",
        "models",
        "osc",
        "overlay",
        "customize",
        "settings",
    ]) {
        assert.match(navigation, new RegExp(`id:\\s*"${route}"`));
    }
    assert.doesNotMatch(navigation, /id:\s*"engines"/);
    assert.doesNotMatch(navigation, /id:\s*"setup"/);
    assert.doesNotMatch(navigation, /item\.id === "setup"/);
});

test("every top-level tab shows its own line icon before the label", () => {
    const navigation = read(
        "src-ui", "views", "app", "main_page", "main_section",
        "live_weave_navigation", "LiveWeaveNavigation.jsx",
    );
    const start = navigation.indexOf("const NAVIGATION_ITEMS = [");
    const items = [...navigation.slice(start, navigation.indexOf("];", start)).matchAll(/\{ id: "([a-z_]+)"[^}]*\}/g)];
    assert.equal(items.length, 7);

    const icons = new Map([...navigation.matchAll(/import (\w+) from "@images\/(nav_[a-z_]+\.svg)\?react";/g)]
        .map(([, name, file]) => [name, file]));
    const used = items.map(([entry, id]) => {
        const icon = entry.match(/Icon: (\w+)/)?.[1];
        assert.ok(icons.has(icon), `${id} has a nav icon`);
        return icon;
    });
    assert.equal(new Set(used).size, 7, "each tab has a different icon");

    for (const file of icons.values()) {
        const svg = read("src-ui", "views", "assets", file);
        assert.match(svg, /fill="none"/, file);
        assert.match(svg, /stroke="currentColor"/, file);
    }
    assert.match(navigation, /<item\.Icon className=\{styles\.navigation_icon\} aria-hidden="true" \/>\s*\{t\(item\.labelKey\)\}/);
    const styles = read(
        "src-ui", "views", "app", "main_page", "main_section",
        "live_weave_navigation", "LiveWeaveNavigation.module.scss",
    );
    // The app's global svg fill would otherwise paint the line icons solid.
    assert.match(styles, /\n\.navigation_icon \{[^}]*fill: none;/);
});

test("runtime state starts without prototype telemetry, languages, or conversation messages", () => {
    const store = read("src-ui", "logics", "store.js");

    assert.doesNotMatch(store, /PREVIEW_RESOURCE_USAGE/);
    assert.doesNotMatch(store, /PREVIEW_MESSAGE_LOGS/);
    assert.doesNotMatch(store, /createPreviewYourLanguagePresetMap/);
    assert.doesNotMatch(store, /createPreviewTargetLanguagePresetMap/);
    assert.doesNotMatch(store, /generateTestConversationData/);
});

test("Vite keeps its cache inside the isolated worktree rather than the shared dependency junction", () => {
    const viteConfig = read("vite.config.js");

    assert.match(viteConfig, /cacheDir:\s*path\.resolve\(__dirname,\s*"\.vite-cache"\)/);
});

test("closing legacy settings returns the approved shell to the Live route", () => {
    const configPage = read("src-ui", "views", "app", "config_page", "ConfigPage.jsx");
    const topbar = read("src-ui", "views", "app", "config_page", "topbar", "Topbar.jsx");

    assert.match(configPage, /const closeConfigPage = [\s\S]*?setIsOpenedConfigPage\(false\);[\s\S]*?updateExperienceRoute\("live"\);/);
    assert.match(configPage, /<Topbar[\s\S]*?onClose=\{closeConfigPage\}/);
    assert.match(topbar, /export const Topbar = \(\{ searchQuery, setSearchQuery, onClose \}\)/);
    assert.match(topbar, /onClick=\{onClose\}/);
});
