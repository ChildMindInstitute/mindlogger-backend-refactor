import pytest

from apps.shared.domain.custom_validations import InvalidNameError, validate_name


@pytest.mark.parametrize(
    "name",
    (
        "https://example.com",
        "http://example",
        "Visit www.example.com",
        "Verify at example.com",
        "Contact me@example.org",
        "Verify at évil.com",
        "Verify at ex\u0430mple.com",  # Cyrillic "а"
        "Verify at example.app",
        "Verify at пример.рф",
    ),
)
def test_validate_name_rejects_link(name: str):
    with pytest.raises(InvalidNameError):
        validate_name(name)


@pytest.mark.parametrize(
    "name",
    (
        "Week 1 Survey",
        "Ph.D. Study",
        "Version 2.0",
        "U.S.A. Study",
        "Mood. Tracker",
        "Dose 1.5mg",
        "A/B Trails iPad",
        "José Ñúñez",
        "J.Smith",
        "St.Louis",
    ),
)
def test_validate_name_accepts_name_without_link(name: str):
    assert validate_name(name) == name
