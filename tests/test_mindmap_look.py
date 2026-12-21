"""Mind map colours (design mindmap §7.5): ink reads on the tint of every tone, a tone reads on the paper."""
import pytest

from askdb import look, mindmap_svg

TONES = list(mindmap_svg.BRANCH_TONES) + ["gray"]


@pytest.mark.parametrize("mode", look.MODES)
def test_ink_on_every_tint_is_seven_to_one(mode):
    colours = look.colours(mode)
    for tone in TONES:
        assert look.contrast(colours["ink"], colours[f"{tone}-t"]) >= 7, (mode, tone)
    assert look.contrast(colours["ink"], colours["acctint"]) >= 7, mode   # the root


@pytest.mark.parametrize("mode", look.MODES)
def test_every_tone_is_three_to_one_on_the_paper(mode):
    colours = look.colours(mode)
    for tone in [*mindmap_svg.BRANCH_TONES, "acc"]:
        assert look.contrast(colours[tone], colours["paper"]) >= 3, (mode, tone)
    assert look.contrast(colours["muted"], colours["paper"]) >= 3   # the link line


def test_the_picture_uses_only_looks_that_exist():
    from askdb import diagram_svg
    for tone in mindmap_svg.BRANCH_TONES:
        assert f"box-{tone}" in diagram_svg.LOOKS
    assert {"box-acc", "box-gray-x", "ln", "name", "sub"} <= set(diagram_svg.LOOKS)
    assert len(mindmap_svg.BRANCH_TONES) == 6 and set(mindmap_svg.BRANCH_TONES) <= set(look.get("tones"))
