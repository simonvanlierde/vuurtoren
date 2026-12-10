"""Suite-wide test settings."""

from hypothesis import settings

# Per-example time varies with runner load and with mutmut's trampolines; a deadline
# turns that into FlakyFailure, which aborts mutmut's stats run and fakes mutant kills.
settings.register_profile("repo", deadline=None)
settings.load_profile("repo")
