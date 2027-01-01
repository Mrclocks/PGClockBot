"""The design ratchet finds the checkable design-rule violations in templates and stylesheets."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import design_check
from scripts.design_check import css_findings, findings_for, template_findings


def rules(findings) -> list[str]:
    return sorted(f.rule for f in findings)


class TemplateRuleTests(unittest.TestCase):
    def test_a_modal_outside_the_design_system_is_found(self) -> None:
        self.assertEqual(rules(template_findings('<div class="ui-modal" id="m"></div>')), ["modal-not-ds"])

    def test_conditional_classes_are_read_without_their_jinja_tags(self) -> None:
        html = '<div class="ui-modal ds{% if open %} open{% endif %}" id="m"><div class="ui-modal-panel"></div></div>'
        self.assertEqual(template_findings(html), [])

    def test_a_cancel_button_in_a_form_modal_is_found(self) -> None:
        html = ('<div class="ui-modal ds" id="m"><form><div class="ds-foot">'
                '<button class="btn">ذخیره</button><button type="button" class="btn btn-ghost" data-modal-close>انصراف</button>'
                '</div></form></div>')
        self.assertEqual(rules(template_findings(html)), ["form-modal-cancel"])

    def test_a_dialog_keeps_its_cancel_button(self) -> None:
        html = ('<div class="ui-modal ds ds-dialog" id="d"><form>'
                '<button type="button" class="btn btn-ghost" data-modal-close>انصراف</button></form></div>')
        self.assertEqual(template_findings(html), [])

    def test_the_header_close_button_is_not_a_cancel_button(self) -> None:
        html = ('<div class="ui-modal ds" id="m"><div class="ui-modal-head">'
                '<button type="button" class="icon-btn" data-modal-close aria-label="بستن"></button></div></div>')
        self.assertEqual(template_findings(html), [])

    def test_a_footer_macro_with_cancel_counts_only_outside_a_dialog(self) -> None:
        form_modal = '<div class="ui-modal ds" id="m">\n{{ ds_foot(\'ذخیره\', cancel=true) }}\n</div>'
        dialog = '<div class="ui-modal ds ds-dialog" id="d">\n{{ ds_foot(\'حذف\', cancel=true) }}\n</div>'
        self.assertEqual(rules(template_findings(form_modal)), ["form-modal-cancel"])
        self.assertEqual(template_findings(dialog), [])

    def test_the_panel_inside_a_dialog_does_not_hide_the_dialog(self) -> None:
        dialog = ('<div class="ui-modal ds ds-dialog" id="d">\n<div class="ui-modal-panel" role="dialog">\n'
                  '<form>\n{{ ds_foot(\'ابطال\', cancel=true) }}\n</form>\n</div>\n</div>')
        self.assertEqual(template_findings(dialog), [])
        form_modal = dialog.replace(" ds-dialog", "")
        self.assertEqual(rules(template_findings(form_modal)), ["form-modal-cancel"])

    def test_a_share_drawn_as_anything_but_the_one_bar_is_found(self) -> None:
        for role in ("progressbar", "meter"):
            self.assertEqual(rules(template_findings(f'<div class="ring" role="{role}"></div>')), ["bar"])
            self.assertEqual(template_findings(f'<div class="share-bar{{% if live %}} is-live{{% endif %}}" role="{role}"></div>'), [])

    def test_inline_styles_are_found(self) -> None:
        self.assertEqual(rules(template_findings('<p style="margin-top: 7px">x</p>')), ["inline-style"])

    def test_a_hint_of_two_directions_in_a_left_to_right_field_is_found(self) -> None:
        self.assertEqual(rules(template_findings('<input dir="ltr" placeholder="کلید API از پنل">')), ["mixed-placeholder"])
        self.assertEqual(rules(template_findings('<input dir="ltr" placeholder="{% if x %}اختیاری{% else %}@username یا شماره{% endif %}">')), ["mixed-placeholder"])
        self.assertEqual(template_findings('<input dir="ltr" placeholder="{% if x %}اختیاری{% else %}123456789{% endif %}">'), [])
        self.assertEqual(template_findings('<input placeholder="مثلاً ۳۰ GB">'), [])

    def test_a_left_to_right_table_cell_is_found_and_an_isolated_value_is_not(self) -> None:
        self.assertEqual(rules(template_findings('<td class="mono" dir="ltr">{{ u.username }}</td>')), ["cell-direction"])
        self.assertEqual(rules(template_findings('<th dir="auto">x</th>')), ["cell-direction"])
        self.assertEqual(template_findings('<td class="mono"><bdi dir="ltr">{{ u.username }}</bdi></td>'), [])

    def test_a_list_whose_rows_do_not_open_is_found(self) -> None:
        row = '<tr><td class="{}">x</td></tr></table>'
        self.assertEqual(rules(template_findings('<table class="table">' + row.format("li-tap"))), ["list-row"])
        self.assertEqual(rules(template_findings('<table class="table-list-sm">' + row.format("plain"))), ["list-row"])
        self.assertEqual(template_findings('<table class="table-list-sm">' + row.format("li-tap")), [])
        self.assertEqual(template_findings('<table class="table-compact">' + row.format("plain")), [])

    def test_a_file_input_outside_the_upload_box_is_found(self) -> None:
        field = '<input type="file" name="photo">'
        self.assertEqual(rules(template_findings(f'<label class="form-field">{field}</label>')), ["plain-upload"])
        self.assertEqual(template_findings(f'<label class="upload-box is-row">{field}</label>'), [])

    def test_a_layout_transition_is_found_and_compositor_motion_is_not(self) -> None:
        self.assertEqual(rules(css_findings(".bar i { transition: width 0.3s ease; }")), ["layout-motion"])
        self.assertEqual(rules(css_findings(".dock { transition: right var(--motion-med); }")), ["layout-motion"])
        smooth = ".fill { transition: clip-path var(--motion-med), opacity var(--motion-fast), transform 1s; }"
        self.assertEqual(css_findings(smooth), [])
        self.assertEqual(css_findings(".x { transition: border-color var(--motion-fast); }"), [])

    def test_a_raw_gap_is_found_and_a_token_gap_is_not(self) -> None:
        self.assertEqual(rules(css_findings(".grid { gap: 12px; }")), ["raw-gap"])
        self.assertEqual(rules(css_findings(".grid { row-gap: 10px; column-gap: var(--space-2); }")), ["raw-gap"])
        self.assertEqual(css_findings(".grid { gap: var(--section-gap); }"), [])
        self.assertEqual(css_findings(".grid { gap: var(--space-1, 0.25rem) 0; }"), [])

    def test_a_custom_property_that_refers_to_itself_is_found(self) -> None:
        self.assertEqual(rules(css_findings(":root {\n  --ok-solid: var(--ok-solid);\n}")), ["token-loop"])
        self.assertEqual(rules(css_findings(":root {\n  --a: var(--a, #fff);\n}")), ["token-loop"])
        self.assertEqual(css_findings(":root {\n  --ok-solid: #16a34a;\n  --tone: var(--ok-solid);\n}"), [])

    def test_a_byte_order_mark_in_a_template_is_found(self) -> None:
        self.assertEqual(rules(template_findings('{% from "x.html" import y %}\n\ufeff{% extends "base.html" %}')), ["bom"])
        self.assertEqual(template_findings('{% extends "base.html" %}'), [])

    def test_a_hand_drawn_icon_is_found_but_a_data_graphic_is_not(self) -> None:
        icon = '<svg class="ico" viewBox="0 0 24 24"><path d="M6 6l12 12"/></svg>'
        small = '<svg viewBox="0 0 16 16"><path d="M4 4l8 8"/></svg>'
        gauge = '<svg viewBox="0 0 120 120"><circle cx="60" cy="60" r="52"/></svg>'
        self.assertEqual(rules(template_findings(icon)), ["inline-svg"])
        self.assertEqual(rules(template_findings(small)), ["inline-svg"])
        self.assertEqual(template_findings(gauge), [])

    def test_a_style_that_only_passes_data_to_css_is_allowed(self) -> None:
        self.assertEqual(template_findings('<span style="--tag-color: {{ tag.hex }}">x</span>'), [])
        self.assertEqual(template_findings('<i style="--p: {{ pct }}; --w: 4">x</i>'), [])
        mixed = '<i style="--p: {{ pct }}; width: 40%">x</i>'
        self.assertEqual(rules(template_findings(mixed)), ["inline-style"])

    def test_hand_written_svg_is_found_outside_the_icon_set(self) -> None:
        svg = '<span><svg viewBox="0 0 24 24"><path d="M0 0"/></svg></span>'
        self.assertEqual(rules(findings_for("app/web/templates/page.html", svg)), ["inline-svg"])
        self.assertEqual(findings_for("app/web/templates/_icons.html", svg), [])


class StylesheetRuleTests(unittest.TestCase):
    def test_literal_colours_in_rules_are_found(self) -> None:
        css = ".x { color: #ff0000; border: 1px solid #abc; }"
        self.assertEqual(rules(css_findings(css)), ["raw-colour", "raw-colour"])

    def test_a_colour_function_is_a_literal_colour_but_a_mix_of_tokens_is_not(self) -> None:
        css = (".a { background: rgba(0, 0, 0, 0.3); }\n.b { color: hsl(20 80% 50%); }\n"
               ".c { color: color-mix(in srgb, var(--ok) 20%, transparent); }\n.d { --line: rgb(1 2 3); color: var(--line); }")
        self.assertEqual(rules(css_findings(css)), ["raw-colour", "raw-colour"])

    def test_a_comment_over_several_lines_is_not_code(self) -> None:
        self.assertEqual(css_findings("/* once it was\n   color: #fff with !important\n   and font-size: 11px */\n.a { color: var(--x); }"), [])

    def test_a_gradient_is_only_a_token_or_a_mask(self) -> None:
        self.assertEqual(rules(css_findings(".card { background: linear-gradient(var(--a), var(--b)); }")), ["raw-gradient"])
        allowed = (":root { --glow: radial-gradient(red, blue); }\n.x { -webkit-mask-image: linear-gradient(var(--a), transparent); }")
        self.assertEqual(rules(css_findings(allowed)), [])
        card = ".state-card { background: linear-gradient(var(--a), var(--b)); }"
        self.assertEqual(findings_for("app/web/static/state-card.css", card), [])

    def test_glass_is_found_outside_the_files_that_float_at_the_edge(self) -> None:
        self.assertEqual(rules(css_findings(".card { backdrop-filter: blur(9px); }")), ["raw-glass"])
        self.assertEqual(css_findings(".card { backdrop-filter: none; }"), [])
        glass = ".bar { backdrop-filter: var(--dock-glass-blur); }"
        self.assertEqual(rules(findings_for("app/web/static/new-feature.css", glass)), ["raw-glass"])
        self.assertEqual(findings_for("app/web/static/panel-nav-modes.css", glass), [])

    def test_literal_text_sizes_are_found_and_scale_tokens_are_not(self) -> None:
        css = ".a { font-size: 13px; }\n.b { font: 600 11px/1 monospace; }\n.c { font-size: var(--fs-2); }"
        self.assertEqual(rules(css_findings(css)), ["raw-font-size", "raw-font-size"])

    def test_scale_definitions_may_hold_literal_sizes(self) -> None:
        self.assertEqual(css_findings(":root {\n  --fs-1: 11px;\n  --radius: 20px;\n}"), [])

    def test_literal_padding_and_margin_are_found(self) -> None:
        css = (".a { padding: 6px 14px; }\n.b { margin-top: 0.75rem; }\n.c { margin: 0 -16px; }\n"
               ".d { padding: 0 var(--space-2); margin: 0 auto; }\n.e { padding-left: calc(var(--space-2) + 14px); }\n"
               ".f { margin-top: 1px; }\n.g { padding: calc((28px - var(--ico-sm)) / 2) 0; }\n.h { scroll-padding: 90px; }")
        self.assertEqual([(f.rule, f.line) for f in css_findings(css)], [("raw-space", 1), ("raw-space", 2), ("raw-space", 3)])

    def test_literal_radii_are_found_but_zero_and_percent_are_not(self) -> None:
        css = ".a { border-radius: 12px; }\n.b { border-top-left-radius: 0; }\n.c { border-radius: 50%; }\n.d { border-radius: var(--radius); }"
        self.assertEqual(rules(css_findings(css)), ["raw-radius"])

    def test_important_is_found(self) -> None:
        self.assertEqual(rules(css_findings(".a { color: var(--x) !important; }")), ["important"])

    def test_tokens_and_comments_may_hold_colours(self) -> None:
        css = ":root {\n  --brand: #f97316;\n}\n/* was #000 */\n.x { color: var(--brand); }"
        self.assertEqual(css_findings(css), [])


class WindowAndFoldTests(unittest.TestCase):
    def test_a_setting_in_a_window_is_found_and_an_item_is_not(self) -> None:
        page = "app/web/templates/x.html"
        self.assertEqual(rules(findings_for(page, "{% call ds_modal('modal-wheel-settings', 'gear', 'x') %}")), ["settings-window"])
        self.assertEqual(rules(findings_for(page, '<div class="ui-modal ds" id="modal-reseller-settings"></div>')), ["settings-window"])
        self.assertEqual(findings_for(page, "{% call ds_modal('modal-reward-new', 'gift', 'x') %}"), [])

    def test_a_dangerous_form_inside_a_fold_is_found(self) -> None:
        form = '<form action="/users/1/delete" data-confirm="?" data-confirm-danger="1"></form>'
        page = "app/web/templates/x.html"
        self.assertEqual(rules(findings_for(page, f'<details class="ds-fold"><div class="edit-section-body">{form}</div></details>')),
                         ["danger-in-fold"])
        in_a_row = f'<details class="ds-fold"><div class="edit-section-body"><div class="svc-item">{form}</div></div></details>'
        self.assertEqual(findings_for(page, in_a_row), [])

    def test_a_hover_that_would_stay_after_a_tap_is_found(self) -> None:
        sheet = "app/web/static/x.css"
        self.assertEqual(rules(findings_for(sheet, "tr:hover td { color: inherit; }")), ["sticky-hover"])
        self.assertEqual(rules(findings_for(sheet, "@media (max-width: 9px) {\n  .a:hover { opacity: 1; }\n}")), ["sticky-hover"])
        pointer = "@media (hover: hover) and (pointer: fine) {\n  .a { gap: 0; }\n  .a:hover { opacity: 1; }\n}\n.b { gap: 0; }"
        self.assertEqual(findings_for(sheet, pointer), [])

    def test_a_box_with_a_scrollbar_of_its_own_is_found(self) -> None:
        sheet = "app/web/static/x.css"
        self.assertEqual(rules(findings_for(sheet, ".a { scrollbar-width: thin; }")), ["scrollbar"])
        self.assertEqual(rules(findings_for(sheet, ".a { scrollbar-color: red var(--fill); }")), ["scrollbar"])
        self.assertEqual(findings_for(sheet, ".a { scrollbar-width: none; }"), [])


class ScopeTests(unittest.TestCase):
    def test_only_panel_templates_and_stylesheets_are_checked(self) -> None:
        self.assertEqual(findings_for("app/services/x.py", '<div class="ui-modal">'), [])
        self.assertEqual(findings_for("app/web/static/guide/a.css", ".x { color: #000; }"), [])
        self.assertEqual(rules(findings_for("app/web/static/panel-ds.css", ".x { color: #000; }")), ["raw-colour"])


if __name__ == "__main__":
    unittest.main()


class StrictRuleTests(unittest.TestCase):
    """Rules the panel fully meets fail on any finding in any tracked file, not only on growth."""

    def test_every_strict_rule_is_a_known_rule(self) -> None:
        self.assertLessEqual(design_check.STRICT_RULES, set(design_check.RULE_HELP))

    def test_one_finding_anywhere_is_reported_even_in_an_unchanged_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app/web/templates").mkdir(parents=True)
            (root / "app/web/templates/old.html").write_text('<p style="margin: 0">x</p>', encoding="utf-8")
            (root / "app/web/templates/fine.html").write_text('<p class="muted">x</p>', encoding="utf-8")
            files = "app/web/templates/old.html\napp/web/templates/fine.html\n"
            with patch.object(design_check, "ROOT", root), patch.object(design_check, "_git", return_value=files):
                found = design_check.strict_findings()
        self.assertEqual([(path, f.rule) for path, f in found], [("app/web/templates/old.html", "inline-style")])

    def test_the_panel_meets_every_strict_rule_today(self) -> None:
        self.assertEqual(design_check.strict_findings(), [])
