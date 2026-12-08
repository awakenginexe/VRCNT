"""Overlay colors: users pick four, the rest follow them so the overlay stays matte."""

OVERLAY_USER_COLOR_DEFAULTS = {
    "background": "#000000",
    "text": "#F4F4F5",
    "sent": "#38BDF8",
    "received": "#A78BFA",
}

# The neon defaults shipped before 6.2.0. A saved palette that still holds one gets the new default.
# shortcut: someone who picks an old default on purpose is upgraded too; keep an explicit flag if that is ever reported.
LEGACY_OVERLAY_USER_COLOR_DEFAULTS = {
    "text": "#F4F7FA",
    "sent": "#00E5FF",
    "received": "#E680DC",
}


def derive_overlay_color_palette(user_colors: dict) -> dict:
    """Build every overlay role from the four user colors (upper-case #RRGGBB values)."""
    colors = {
        role: user_colors.get(role)
        if user_colors.get(role) and user_colors.get(role) != LEGACY_OVERLAY_USER_COLOR_DEFAULTS.get(role)
        else fallback
        for role, fallback in OVERLAY_USER_COLOR_DEFAULTS.items()
    }
    return {
        "primary": colors["text"],
        "secondary": colors["text"],
        "background": colors["background"],
        "panel": colors["background"],
        "border": "#2A2A2E",
        "text": colors["text"],
        "textMuted": "#A1A1AA",
        "sent": colors["sent"],
        "received": colors["received"],
        "translation": colors["text"],
        "success": "#5BE2B5",
        "warning": "#F2B84B",
        "error": "#FF7180",
        "info": colors["sent"],
    }
