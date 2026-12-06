// Left-to-right order of the top tabs; a page slides in from the side of the tab it came from.
export const PAGE_ORDER = ["live", "models", "translation_models", "overlay", "osc", "customize", "settings"];

const SAME_TAB = { engines: "models" };
const tabIndex = (route) => PAGE_ORDER.indexOf(SAME_TAB[route] ?? route);

export const slideDirection = (from, to) => {
    const fromIndex = tabIndex(from);
    const toIndex = tabIndex(to);
    if (fromIndex < 0 || toIndex < 0 || fromIndex === toIndex) return null;
    return toIndex > fromIndex ? "forward" : "back";
};

// Settings opens over the Live page, so both keep the same page mounted underneath.
export const pageKeyFor = (route) => {
    if (route === "engines") return "models";
    if (!route || route === "settings") return "live";
    return route;
};
