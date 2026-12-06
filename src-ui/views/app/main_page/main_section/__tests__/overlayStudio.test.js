import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";

const readSource = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

test("Overlay Studio is a production route wired to desktop and VR overlay state", () => {
    const mainPage = readSource("../../MainPage.jsx");
    const navigation = readSource("../live_weave_navigation/LiveWeaveNavigation.jsx");
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const preview = readSource("../../../desktop_overlay/DesktopOverlayPreview.jsx");
    const overlayApp = readSource("../../../desktop_overlay/DesktopOverlayApp.jsx");

    assert.match(mainPage, /currentExperienceRoute\.data === "overlay"/);
    assert.match(mainPage, /<OverlayStudio\s*\/>/);
    assert.match(navigation, /\{ id: "overlay"/);
    assert.match(studio, /useVr/);
    assert.match(studio, /openDesktopOverlayWindow/);
    assert.match(studio, /applyDesktopOverlayGeometry/);
    assert.match(studio, /setOverlaySmallLogSettings/);
    assert.match(studio, /setOverlayLargeLogSettings/);
    assert.match(studio, /<DesktopOverlayPreview/);
    assert.match(preview, /messageLogs/);
    assert.match(preview, /translationsOnly/);
    assert.match(overlayApp, /fit-to-content/);

    const resetGeometryHandler = studio.match(
        /const resetGeometry = async \(\) => \{[\s\S]*?\n    \};\n\n    const persistOverlayPalette/,
    )?.[0];
    assert.ok(resetGeometryHandler);
    assert.match(resetGeometryHandler, /const nextSettings = await updateDesktopSettings/);
    assert.match(resetGeometryHandler, /applyDesktopOverlayGeometry\(\{ settings: nextSettings \}\)/);
    assert.doesNotMatch(`${studio}\n${preview}`, /RTX\s*5090|fake preview|mock data/i);
});

test("Overlay Studio stays localized and usable in the minimum desktop workspace", () => {
    const styles = readSource("../../overlay_studio/OverlayStudio.module.scss");
    const english = readSource("../../../../../../locales/en.yml");

    assert.match(styles, /grid-template-columns:\s*minmax\(0, 1\.1fr\) minmax\(30rem, 0\.9fr\)/);
    assert.match(styles, /@media \(max-width: 80rem\)/);
    assert.match(styles, /:focus-visible/);
    assert.match(english, /overlay_studio:/);
    for (const key of ["fit_to_content", "reset_size", "desktop_preview", "vr_preview", "accent_color"]) {
        assert.match(english, new RegExp(`\\s${key}:`));
    }
});

test("keeps independent preview and settings stacks", () => {
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const styles = readSource("../../overlay_studio/OverlayStudio.module.scss");

    const previewColumnIndex = studio.indexOf("className={styles.preview_column}");
    const desktopIndex = studio.indexOf("className={styles.desktop_card}");
    const controlsIndex = studio.indexOf("className={styles.control_grid}");
    const geometryIndex = studio.indexOf("className={styles.geometry_card}");
    const vrIndex = studio.indexOf("className={styles.vr_card}");
    const colorsIndex = studio.indexOf("className={styles.overlay_colors_card}");

    assert.ok(previewColumnIndex >= 0, "Preview column should group the visual overlay previews");
    assert.ok(desktopIndex >= 0, "Desktop preview card should remain in Overlay Studio");
    assert.ok(vrIndex > desktopIndex && vrIndex < controlsIndex, "SteamVR preview should follow Desktop in the preview column");
    assert.ok(geometryIndex > controlsIndex, "Geometry controls should be inside the settings column");
    assert.ok(colorsIndex > geometryIndex, "Overlay colors should follow Geometry in the settings column");
    assert.match(
        studio,
        /className=\{styles\.preview_column\}[\s\S]*className=\{styles\.desktop_card\}[\s\S]*className=\{styles\.vr_card\}/,
    );
    assert.match(
        studio,
        /className=\{styles\.control_grid\}[\s\S]*className=\{styles\.geometry_card\}[\s\S]*className=\{styles\.overlay_colors_card\}/,
    );
    assert.match(styles, /\.studio_grid\s*\{[\s\S]*grid-template-columns:\s*minmax\(0, 1\.1fr\) minmax\(30rem, 0\.9fr\)/);
    assert.match(styles, /\.preview_column\s*,?\s*\.control_grid\s*\{[\s\S]*display:\s*flex[\s\S]*flex-direction:\s*column/);
    assert.match(styles, /@media \(max-width: 64rem\)[\s\S]*\.studio_grid\s*\{[\s\S]*grid-template-columns:\s*1fr/);
});

test("VR preview draws the panel the way the headset does", () => {
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const styles = readSource("../../overlay_studio/OverlayStudio.module.scss");
    const frame = styles.match(/\.vr_frame\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";

    // Same background color, alpha and border color as the rendered VR image,
    // on a canvas light enough to see black.
    assert.match(frame, /background:\s*color-mix\(in srgb, var\(--vr-background\) calc\(var\(--vr-background-opacity\) \* 100%\), transparent\)/);
    assert.match(frame, /border:\s*0\.1rem solid var\(--vr-border\)/);
    assert.match(studio, /"--vr-border": overlayPalette\.border/);
    assert.match(studio, /"--vr-background": overlayPalette\.background/);
    assert.doesNotMatch(styles, /\.vr_canvas\s*\{[^}]*background:\s*#050409/);
});

test("VR preview shows the same messages and proportions as the headset", () => {
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const styles = readSource("../../overlay_studio/OverlayStudio.module.scss");
    const frame = styles.match(/\.vr_frame\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";

    // Multiple lines lists up to three messages, in the order the overlay uses.
    assert.match(studio, /selectVrOverlayPreviewEntries\(/);
    assert.match(studio, /mode: vrMode/);
    assert.match(studio, /newestFirst: activeVrSettings\.log_order === "newest_first"/);
    assert.match(studio, /receivedOnly: currentOverlayShowOnlyReceivedMessages\.data === true/);
    assert.match(studio, /vrPreviewEntries\.map\(/);
    assert.doesNotMatch(studio, /lastVisibleText/);

    // Width and height change the panel: its shape follows the canvas, and text
    // keeps its pixel size, so a wider canvas makes the text look smaller.
    assert.match(studio, /\.\.\.createVrOverlayPreviewStyle\(activeVrSettings\)/);
    assert.match(studio, /className=\{styles\.vr_stage\}[\s\S]*className=\{styles\.vr_frame\}/);
    assert.match(frame, /aspect-ratio:\s*var\(--vr-aspect\)/);
    assert.match(frame, /--vr-unit:\s*calc\(100cqi \/ var\(--vr-canvas-width\)\)/);
    // The stage is the panel's width, so 100cqi inside the panel is one panel width.
    assert.match(styles.match(/\.vr_stage\s*\{([\s\S]*?)\n\}/)?.[1] ?? "", /container-type:\s*inline-size/);
});

test("VR settings can go back to their defaults", () => {
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const reset = studio.match(/const resetActiveVrSettings = \(\) => \{[\s\S]*?\n    \};/)?.[0] ?? "";
    const settingsCard = studio.slice(
        studio.indexOf("className={styles.vr_settings_card}"),
        studio.indexOf("className={styles.overlay_colors_card}"),
    );

    assert.match(reset, /setOverlayLargeLogSettings\(ui_configs\.overlay_large_log_default_settings\)/);
    assert.match(reset, /setOverlaySmallLogSettings\(ui_configs\.overlay_small_log_default_settings\)/);
    assert.match(settingsCard, /onClick=\{resetActiveVrSettings\}/);
    assert.match(settingsCard, /t\("config_page\.vr\.restore_default_settings"\)/);
});

test("Overlay Studio splits Desktop and VR into tabs with everyday controls first", () => {
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const styles = readSource("../../overlay_studio/OverlayStudio.module.scss");
    const slice = (from, to) => {
        const start = studio.indexOf(`className={styles.${from}}`);
        const end = studio.indexOf(`className={styles.${to}}`, start);
        assert.ok(start >= 0 && end > start, `${from} should come before ${to}`);
        return studio.slice(start, end);
    };
    const split = (card) => {
        const index = card.indexOf("<details");
        assert.ok(index > 0, "settings card should end with a More options section");
        return [card.slice(0, index), card.slice(index)];
    };

    // One tab list picks which overlay the page is about; Desktop opens first.
    assert.match(studio, /className=\{styles\.target_tabs\}\s+role="tablist"/);
    assert.match(studio, /\["desktop", t\("main_page\.overlay_studio\.tab_desktop"\)\]/);
    assert.match(studio, /\["vr", t\("main_page\.overlay_studio\.tab_vr"\)\]/);
    assert.match(studio, /useState\("desktop"\)/);
    assert.match(styles, /\.target_tabs\s*\{/);

    // The preview cards carry the main actions: open/fit for Desktop, on/off and mode for VR.
    assert.match(slice("desktop_card", "vr_card"), /onClick=\{openDesktopOverlay\}/);
    assert.doesNotMatch(slice("hero", "target_tabs"), /openDesktopOverlay/);
    const vrCard = slice("vr_card", "control_grid");
    assert.match(vrCard, /toggleActiveVrOverlay/);
    assert.match(vrCard, /className=\{styles\.mode_tabs\}/);

    // Rare settings wait in a closed More options section.
    assert.doesNotMatch(studio, /<details[^>]*\sopen/);
    assert.match(studio, /<summary>\{t\("main_page\.overlay_studio\.more_options"\)\}<\/summary>/);

    const [desktopEveryday, desktopMore] = split(slice("geometry_card", "vr_settings_card"));
    for (const setting of [/geometry\.width/, /geometry\.autoHeight/, /desktopSettings\.opacity/, /messageTextScale/]) {
        assert.match(desktopEveryday, setting);
    }
    assert.doesNotMatch(desktopEveryday, /overlay_studio\.max_height/);
    assert.match(desktopMore, /overlay_studio\.max_height/);

    const [vrEveryday, vrMore] = split(slice("vr_settings_card", "overlay_colors_card"));
    for (const setting of [/"background_opacity"/, /"message_text_scale"/, /toggleOverlayShowOnlyTranslatedMessages/, /toggleOverlayShowOnlyReceivedMessages/]) {
        assert.match(vrEveryday, setting);
    }
    // Both tabs call the background slider the same thing.
    assert.match(vrEveryday, /t\("main_page\.overlay_studio\.opacity"\)/);
    assert.doesNotMatch(studio, /background_transparency/);
    for (const setting of [/"canvas_width"/, /"canvas_height"/, /"tracker"/, /"x_pos"/, /"border_enabled"/, /"text_outline_enabled"/, /sample_text_panel/]) {
        assert.doesNotMatch(vrEveryday, setting);
        assert.match(vrMore, setting);
    }

    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        const source = readSource(`../../../../../../locales/${locale}.yml`);
        for (const key of ["target_tabs", "tab_desktop", "tab_vr", "more_options", "desktop_settings", "vr_settings"]) {
            assert.match(source, new RegExp(`\\s${key}:`), `${locale} is missing ${key}`);
        }
    }
});

test("overlay message text size is localized and independent from overall overlay scale", () => {
    const studio = readSource("../../overlay_studio/OverlayStudio.jsx");
    const vrSettings = readSource("../../../config_page/setting_section/setting_box/vr/Vr.jsx");
    const uiConfigs = readSource("../../../../../logics/ui_configs.js");
    const desktopApp = readSource("../../../desktop_overlay/DesktopOverlayApp.jsx");
    const desktopStyles = readSource("../../../desktop_overlay/DesktopOverlayApp.module.scss");
    const previewStyles = readSource("../../../desktop_overlay/DesktopOverlayPreview.module.scss");

    assert.match(studio, /messageTextScale|message_text_scale/);
    assert.match(vrSettings, /message_text_scale/);
    assert.match(uiConfigs, /message_text_scale:\s*1\.0/);
    assert.match(desktopApp, /messageTextScale/);
    assert.match(desktopApp, /readDesktopOverlayPayloadRaw/);
    assert.match(desktopApp, /parseDesktopOverlayPayload/);
    assert.match(desktopApp, /readDesktopOverlayPayloadSnapshot/);
    assert.match(desktopApp, /languageProfilesSignature/);
    assert.doesNotMatch(desktopApp, /\}, \[payload\]\);/);
    assert.match(desktopStyles, /var\(--desktop-overlay-message-text-scale\)/);
    assert.match(previewStyles, /var\(--desktop-overlay-message-text-scale\)/);
    const messageMetaStyles = desktopStyles.match(/\.message_meta\s*\{[\s\S]*?\n\}/)?.[0] ?? "";
    assert.doesNotMatch(messageMetaStyles, /desktop-overlay-message-text-scale/);

    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        const source = readSource(`../../../../../../locales/${locale}.yml`);
        assert.match(source, /message_text_size:/, `${locale} is missing Message Text Size`);
    }
});

test("toggle checkboxes stay inside their label, so clicking one does not scroll the page away", () => {
    const styles = readSource("../../overlay_studio/OverlayStudio.module.scss");
    const block = styles.match(/\.toggle_row,\s*\.switch_label\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";

    // The hidden checkbox is absolutely positioned. Without a positioned label it
    // escapes the scrolling panel, and focusing it scrolls the whole page up.
    assert.match(block, /input\s*\{[^}]*position:\s*absolute/);
    assert.match(block.replace(/input\s*\{[^}]*\}/, ""), /position:\s*relative;/);
});
