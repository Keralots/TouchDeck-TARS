#!/usr/bin/env python3
"""Apply the TARS display patches to a xiaozhi-esp32 checkout.

Kept as a script rather than a .patch file so each edit asserts that it found
what it expected: an upstream refactor fails loudly here instead of silently
producing a build that looks wrong on the bench.

Idempotent -- running it twice is a no-op.

    python3 firmware/patches/apply.py ~/esp/xiaozhi-esp32
"""

from __future__ import annotations

import sys
from pathlib import Path

# The film's TARS shows a dense readout in cyan on black. Nothing rounded,
# nothing coloured by role, no avatar.
ASSISTANT_COLOUR = "0x28E0C8"
USER_COLOUR = "0xB6C2C2"
SYSTEM_COLOUR = "0x5F7070"


class PatchError(Exception):
    pass


def replace_once(text: str, old: str, new: str, what: str) -> str:
    if new in text and old not in text:
        return text  # already applied
    if text.count(old) != 1:
        raise PatchError(
            f"{what}: expected exactly one match, found {text.count(old)}"
        )
    return text.replace(old, new)


def patch_lcd_display(path: Path) -> str:
    text = path.read_text(encoding="utf-8")

    # 1. No centred avatar, ever.
    text = replace_once(
        text,
        """    lv_label_set_text(emoji_label_, MATERIAL_SYMBOLS_ROBOT_2);
}""",
        """    lv_label_set_text(emoji_label_, MATERIAL_SYMBOLS_ROBOT_2);
    // TARS: the panel is a readout, not a face. Keep the logo hidden so it
    // never sits behind the transcript.
    lv_obj_add_flag(emoji_label_, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(emoji_image_, LV_OBJ_FLAG_HIDDEN);
}""",
        "hide the centred logo",
    )

    # 2. Do not bring it back when the transcript is cleared.
    text = replace_once(
        text,
        """    // Show the centered AI logo (emoji_label_) again
    if (emoji_label_ != nullptr) {
        lv_obj_remove_flag(emoji_label_, LV_OBJ_FLAG_HIDDEN);
    }""",
        """    // TARS: an empty transcript should look like an idle terminal, so the
    // logo stays hidden here too.""",
        "keep the logo hidden on clear",
    )

    # 3. SetEmotion lives outside the #if and un-hides the avatar every time an
    #    emotion arrives, so hiding it once during setup is not enough.
    text = replace_once(
        text,
        """void LcdDisplay::SetEmotion(const char* emotion) {
    if (!setup_ui_called_) {""",
        """void LcdDisplay::SetEmotion(const char* emotion) {
    // TARS: no avatar. The gateway still sends emotions -- they drive nothing
    // on screen, and this is where the face would otherwise come back.
    (void)emotion;
    return;

    if (!setup_ui_called_) {""",
        "disable the emotion avatar",
    )

    # 4. Flatten the bubble into a console line and label the speaker in text.
    text = replace_once(
        text,
        """    // Create a message bubble
    lv_obj_t* msg_bubble = lv_obj_create(content_);
    lv_obj_set_style_radius(msg_bubble, 8, 0);
    lv_obj_set_scrollbar_mode(msg_bubble, LV_SCROLLBAR_MODE_OFF);
    lv_obj_set_style_border_width(msg_bubble, 0, 0);
    lv_obj_set_style_pad_all(msg_bubble, lvgl_theme->spacing(4), 0);

    // Create the message text
    lv_obj_t* msg_text = lv_label_create(msg_bubble);
    lv_label_set_text(msg_text, content);""",
        """    // TARS: a console readout, not a messaging app. No bubble, no radius, no
    // background -- every line sits flush left at full width.
    lv_obj_t* msg_bubble = lv_obj_create(content_);
    lv_obj_set_style_radius(msg_bubble, 0, 0);
    lv_obj_set_scrollbar_mode(msg_bubble, LV_SCROLLBAR_MODE_OFF);
    lv_obj_set_style_border_width(msg_bubble, 0, 0);
    lv_obj_set_style_bg_opa(msg_bubble, LV_OPA_TRANSP, 0);
    lv_obj_set_style_pad_all(msg_bubble, 0, 0);
    lv_obj_set_style_pad_bottom(msg_bubble, 2, 0);

    lv_obj_t* msg_text = lv_label_create(msg_bubble);
    // DejaVu Sans Mono, built by deploy/build-font.sh over ASCII, Latin-1 and
    // Latin Extended-A. LVGL's own unscii is a nicer terminal face but is
    // ASCII-only, which would render Polish as empty boxes.
    extern const lv_font_t font_tars_mono_16;
    lv_obj_set_style_text_font(msg_text, &font_tars_mono_16, 0);
    {
        // Mark the speaker in text: colour alone is not readable on a small
        // panel seen at an angle.
        std::string line;
        if (strcmp(role, "user") == 0) {
            line = "> ";
        } else if (strcmp(role, "system") == 0) {
            line = "* ";
        }
        line += content;
        lv_label_set_text(msg_text, line.c_str());
    }""",
        "flatten the message bubble",
    )

    # 5. Console colours, full width, no coloured backgrounds, all left-aligned.
    for role, colour in (
        ("user", USER_COLOUR),
        ("assistant", ASSISTANT_COLOUR),
        ("system", SYSTEM_COLOUR),
    ):
        colour_call = (
            "lvgl_theme->system_text_color()"
            if role == "system"
            else "lvgl_theme->text_color()"
        )
        bubble_colour = (
            f"lvgl_theme->{role}_bubble_color()"
            if role != "system"
            else "lvgl_theme->system_bubble_color()"
        )
        old = f"""        lv_obj_set_style_bg_color(msg_bubble, {bubble_colour}, 0);
        lv_obj_set_style_bg_opa(msg_bubble, LV_OPA_70, 0);
        // Set text color for contrast
        lv_obj_set_style_text_color(msg_text, {colour_call}, 0);

        // Set custom attribute to mark bubble type
        lv_obj_set_user_data(msg_bubble, (void*)"{role}");

        // Set appropriate width for content
        lv_obj_set_width(msg_bubble, LV_SIZE_CONTENT);
        lv_obj_set_height(msg_bubble, LV_SIZE_CONTENT);

        // Don't grow
        lv_obj_set_style_flex_grow(msg_bubble, 0, 0);"""
        new = f"""        // TARS: flat line, no background, full width.
        lv_obj_set_style_bg_opa(msg_bubble, LV_OPA_TRANSP, 0);
        lv_obj_set_style_text_color(msg_text, lv_color_hex({colour}), 0);
        lv_obj_set_user_data(msg_bubble, (void*)"{role}");
        // Measure the parent's inner width rather than using a percentage:
        // LV_PCT(100) counts the padding too, so lines overflowed to the right
        // and the view drifted sideways, clipping the first character.
        lv_obj_set_width(msg_bubble, lv_obj_get_content_width(content_));
        lv_obj_set_width(msg_text, LV_PCT(100));
        lv_label_set_long_mode(msg_text, LV_LABEL_LONG_WRAP);
        lv_obj_set_height(msg_bubble, LV_SIZE_CONTENT);
        lv_obj_set_style_flex_grow(msg_bubble, 0, 0);
        lv_obj_scroll_to_x(content_, 0, LV_ANIM_OFF);"""
        text = replace_once(text, old, new, f"console styling for {role} lines")

    return text


def patch_wifi_board(path: Path) -> str:
    """Rebrand the setup access point.

    The board advertises "Xiaozhi-XXXX" when it needs Wi-Fi credentials, and
    uses the same name as its DHCP hostname. This is our robot, so it should
    say so on the network.
    """
    text = path.read_text(encoding="utf-8")
    return replace_once(
        text,
        '    config.ssid_prefix = "Xiaozhi";',
        '    config.ssid_prefix = "TARS";',
        "rebrand the config access point",
    )


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    root = Path(sys.argv[1])
    jobs = (
        (root / "main" / "display" / "lcd_display.cc", patch_lcd_display),
        (root / "main" / "boards" / "common" / "wifi_board.cc", patch_wifi_board),
    )

    for target, patcher in jobs:
        if not target.exists():
            print(f"not a xiaozhi-esp32 checkout: {target} missing", file=sys.stderr)
            return 1

    changed = False
    for target, patcher in jobs:
        try:
            patched = patcher(target)
        except PatchError as exc:
            print(
                f"{target.name}: patch does not fit this version: {exc}",
                file=sys.stderr,
            )
            return 1
        if patched != target.read_text(encoding="utf-8"):
            target.write_text(patched, encoding="utf-8")
            print(f"patched {target}")
            changed = True

    if not changed:
        print("patches already applied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
