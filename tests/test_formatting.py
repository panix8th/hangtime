from hangtime.core.formatting import (
    format_dhms,
    format_grams,
    format_hm,
    format_hms,
    format_signed_grams,
    format_signed_hm,
)


def test_hours_and_minutes_round_like_bambu_studio():
    assert format_hm(21136.9) == "5:52"  # 5h 52m 16s
    assert format_hm(21631) == "6:01"  # 6h 0m 31s
    assert format_hm(21629) == "6:00"
    assert format_hm(0) == "0:00"


def test_signed_differences():
    assert format_signed_hm(-4320) == "-1:12"
    assert format_signed_hm(300) == "+0:05"
    assert format_signed_hm(-10) == "0:00"


def test_bambu_long_format():
    assert format_dhms(21136.9) == "5h 52m 16s"
    assert format_dhms(93784) == "1d 2h 3m 4s"
    assert format_dhms(2703) == "45m 3s"
    assert format_dhms(12.4) == "12s"


def test_hours_minutes_seconds_for_tables():
    assert format_hms(649.6) == "0:10:50"
    assert format_hms(21136.9) == "5:52:17"
    assert format_hms(0.4) == "0:00:00"
    assert format_hms(-75) == "-0:01:15"


def test_grams():
    assert format_grams(119.1684) == "119.2 g"
    assert format_signed_grams(-8.4) == "-8.4 g"
    assert format_signed_grams(1.26) == "+1.3 g"
    assert format_signed_grams(-0.04) == "0.0 g"
