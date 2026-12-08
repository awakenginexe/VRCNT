import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { getAppCssVariables } from "../colorPalette.js";

const root = path.resolve(import.meta.dirname, "../../../..");
const readSource = (relativePath) => readFileSync(path.join(root, relativePath), "utf8");

test("the app and desktop overlay use one editable semantic visual system", () => {
    const app = readSource("src-ui/views/app/App.jsx");
    const overlay = readSource("src-ui/views/app/desktop_overlay/DesktopOverlayApp.jsx");
    const appearance = readSource("src-ui/views/app/config_page/setting_section/setting_box/appearance/Appearance.jsx");
    const variables = readSource("src-ui/views/app/_index_css/variables.css");
    const mainSection = readSource("src-ui/views/app/main_page/main_section/MainSection.module.scss");
    const configPage = readSource("src-ui/views/app/config_page/ConfigPage.module.scss");
    const languageSelector = readSource("src-ui/views/app/main_page/main_section/language_selector/LanguageSelector.module.scss");
    const messageContainer = readSource("src-ui/views/app/main_page/main_section/message_container/MessageContainer.module.scss");
    const messageLog = readSource("src-ui/views/app/main_page/main_section/message_container/log_box/message_container/MessageContainer.module.scss");
    const messageSubMenu = readSource("src-ui/views/app/main_page/main_section/message_container/log_box/message_container/message_sub_menu_container/MessageSubMenuContainer.module.scss");
    const overlayStyles = readSource("src-ui/views/app/desktop_overlay/DesktopOverlayApp.module.scss");

    assert.doesNotMatch(app, /THEME_ACCENT_CLASSES|theme_accent/);
    assert.doesNotMatch(overlay, /THEME_ACCENT_CLASSES|theme_accent/);
    assert.doesNotMatch(appearance, /ThemeAccentContainer|THEME_ACCENTS/);
    assert.doesNotMatch(variables, /\.theme-midnight-purple|\.theme-emerald-green|\.theme-sakura-pink/);
    const appVariables = getAppCssVariables();
    assert.equal(appVariables["--accent_color"], "#38BDF8");
    assert.equal(appVariables["--bg_gradient_start"], "#000000");
    assert.equal(appVariables["--success_color"], "#5BE2B5");
    assert.equal(appVariables["--canvas_color"], "#000000");
    assert.match(variables, /--palette_primary_color:\s*#38BDF8/i);
    assert.match(variables, /--palette_background_start_color:\s*#000000/i);
    assert.match(variables, /--palette_success_color:\s*#5BE2B5/i);
    assert.match(variables, /--palette_canvas_color:\s*#000000/i);
    assert.match(variables, /--surface_overlay_color:/);
    assert.doesNotMatch(mainSection, /91,\s*226,\s*181/);
    assert.match(configPage, /var\(--canvas_color\)/);
    assert.match(languageSelector, /@include liquid_glass\(popover\)/);
    assert.match(messageContainer, /@include liquid_glass\(card/);
    assert.doesNotMatch(messageLog, /color:\s*var\(--success_bc_color\)/);
    assert.doesNotMatch(messageLog, /color-mix\(in srgb,\s*var\(--success_bc_color\)/);
    assert.match(messageLog, /&\.sent_message\s*\{\s*color:\s*var\(--role_speak_color\)/);
    assert.doesNotMatch(messageSubMenu, /var\(--sent_400_color\)/);
    assert.match(messageSubMenu, /color:\s*var\(--accent_color\)/);
    assert.match(messageSubMenu, /background-color:\s*var\(--accent_color\)/);
    assert.match(overlayStyles, /&\.sent\s*\{[\s\S]*?margin-left:\s*auto/);
    assert.match(overlayStyles, /&\.received\s*\{[\s\S]*?margin-right:\s*auto/);
    assert.match(overlayStyles, /var\(--overlay_panel_color\)/);
    assert.match(overlayStyles, /var\(--overlay_border_color_rgb\)/);
});

test("desktop overlay bubbles are matte: no direction tint, white message text, label carries the color", () => {
    for (const file of ["DesktopOverlayApp.module.scss", "DesktopOverlayPreview.module.scss"]) {
        const styles = readSource(`src-ui/views/app/desktop_overlay/${file}`);
        // Sent and received cards differ only by side and label color, not by a tinted fill.
        assert.doesNotMatch(styles, /color-mix\(in srgb,\s*var\(--overlay_(sent|received)_color\)/, file);
        assert.doesNotMatch(styles, /\.message_card\.(sent|received|translation)\s+\.translated_message/, file);
        assert.match(styles, /\.message_card\.sent\s+\.message_meta\s*\{\s*color:\s*var\(--overlay_sent_color\)/, file);
        assert.match(styles, /\.message_card\.received\s+\.message_meta\s*\{\s*color:\s*var\(--overlay_received_color\)/, file);
        assert.doesNotMatch(styles, /accent_gradient/, file);
    }
});
