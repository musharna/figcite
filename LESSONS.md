# Lessons

One line per miss: date, class of miss, the mechanism that now catches it.

- 2026-09-18: a non-security `hashlib.md5` (a content fingerprint) reached master as bandit B324 High, because bandit runs only in the CI security job and never in pre-push; the fingerprint now says `usedforsecurity=False`, and `repo-template` 49e92b3 adds the `bandit-medium-plus` pre-commit hook (reaches figcite on the next `.pre-commit-config.yaml` sync).
- 2026-12-08: input figcite did not write (sidecar/manifest/PNG-chunk JSON, `grab --rect/--dpi`, window titles) reached code that trusted its types, MuPDF and an O(n^2) regex unchecked, and only the nightly fuzz noticed (issue #11); `Record.__post_init__` now checks every field against a table that fails import if a field lacks an entry, `crop()` validates before MuPDF, and `tests/test_fuzz_crashes_issue11.py` pins all nine findings.
