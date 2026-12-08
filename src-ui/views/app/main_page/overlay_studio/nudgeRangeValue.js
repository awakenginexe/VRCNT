// Steps a value by one step, kept in range and rounded to the step's decimals so 0.05 m steps stay exact.
export const nudgeRangeValue = (value, direction, { min, max, step = 1 }) => {
    const decimals = (String(step).split(".")[1] ?? "").length;
    const nextValue = Math.min(max, Math.max(min, Number(value) + direction * step));
    return Number(nextValue.toFixed(decimals));
};
