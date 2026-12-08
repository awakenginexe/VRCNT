import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const root = path.resolve(import.meta.dirname, "../../../../../../");
const readSource = (relativePath) => readFileSync(path.join(root, relativePath), "utf8");

test("Overlay Studio range controls render a visible progress track", () => {
    const styles = readSource("src-ui/views/app/main_page/overlay_studio/OverlayStudio.module.scss");
    const workspace = readSource("src-ui/views/app/main_page/overlay_studio/OverlayStudio.jsx");

    assert.match(workspace, /--range-progress/);
    assert.match(styles, /::-(?:webkit-slider-runnable-track|moz-range-track)/);
    assert.match(styles, /::-(?:webkit-slider-thumb|moz-range-thumb)/);
    assert.match(styles, /var\(--range-progress\)/);
});

test("Customize readability range controls render a visible progress track", () => {
    const styles = readSource("src-ui/views/app/main_page/color_customization/ColorCustomization.module.scss");
    const workspace = readSource("src-ui/views/app/main_page/color_customization/ColorCustomization.jsx");

    assert.match(workspace, /--range-progress/);
    assert.match(styles, /::-(?:webkit-slider-runnable-track|moz-range-track)/);
    assert.match(styles, /::-(?:webkit-slider-thumb|moz-range-thumb)/);
    assert.match(styles, /var\(--range-progress\)/);
});

test("custom slider ends a drag when the pointer is canceled or the window loses focus", () => {
    const slider = readSource("src-ui/views/app/config_page/setting_section/setting_box/_components/slider/Slider.jsx");

    assert.match(slider, /pointercancel/);
    assert.match(slider, /addEventListener\("blur"/);
    assert.match(slider, /removeEventListener\("blur"/);
    assert.match(slider, /setPointerCapture/);
});

test("range step buttons move one step, stay in range and keep decimal steps exact", async () => {
    const { nudgeRangeValue } = await import("../../overlay_studio/nudgeRangeValue.js");

    assert.equal(nudgeRangeValue(3940, 1, { min: 640, max: 7680, step: 10 }), 3950);
    assert.equal(nudgeRangeValue(0.1, 1, { min: -0.5, max: 0.5, step: 0.05 }), 0.15);
    assert.equal(nudgeRangeValue(-0.5, -1, { min: -0.5, max: 0.5, step: 0.05 }), -0.5);
    assert.equal(nudgeRangeValue(200, 1, { min: 40, max: 200, step: 10 }), 200);
});

test("Overlay Studio range controls have step buttons and VR settings show UI scale", () => {
    const workspace = readSource("src-ui/views/app/main_page/overlay_studio/OverlayStudio.jsx");
    const rangeControl = workspace.match(/const RangeControl = \([\s\S]*?\n\};\n/)?.[0] ?? "";

    assert.match(rangeControl, /onClick=\{\(\) => nudge\(-1\)\}/);
    assert.match(rangeControl, /onClick=\{\(\) => nudge\(1\)\}/);
    assert.match(workspace, /updateActiveVrSettings\("ui_scaling", value \/ 100\)/);
});

test("SteamVR range control holds its draft until pointer release", () => {
    const workspace = readSource("src-ui/views/app/main_page/overlay_studio/OverlayStudio.jsx");
    const rangeControl = workspace.match(/const RangeControl = \([\s\S]*?\n\};\n/)?.[0] ?? "";

    assert.ok(rangeControl, "Overlay Studio should define a range control");
    assert.match(rangeControl, /const \[draftValue, setDraftValue\] = useState\(value\)/);
    assert.match(rangeControl, /pendingValueRef/);
    assert.match(rangeControl, /onChange=\{handleRangeChange\}/);
    assert.match(rangeControl, /setPointerCapture/);
    assert.match(rangeControl, /releasePointerCapture/);
    assert.match(rangeControl, /onPointerUp=\{finishRangeDrag\}/);
    assert.match(rangeControl, /value=\{draftValue\}/);
});
