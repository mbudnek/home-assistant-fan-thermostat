# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `LICENSE` file (GPL-3.0-only, matching the declaration in `pyproject.toml`).
- CI workflow running the test suite, ruff lint/format and ty type checks on push
  and pull requests.
- Brand icon (`custom_components/fan_thermostat/brand/icon.png`), served by
  Home Assistant 2026.3+ for the integration list and the Add Integration page.
- This changelog.

### Changed

- Minimum Home Assistant version is now 2026.12.0: the integration depends on the
  core `timer_list` integration, which first shipped in that release.
- The config flow user step preserves entered input when validation fails, instead
  of discarding it.
- Climate entity availability now includes motion sensors, matching the documented
  "any configured input" semantics.
- Device registry `sw_version` is derived from `manifest.json` (single source of
  truth) instead of a second hardcoded copy.
- Motion detection matching uses one shared, documented state set (`on`, `active`,
  `home`) instead of two hardcoded tuples; the supported states are documented in
  the README.
- Tests no longer suppress all `DeprecationWarning`s, so new deprecations surface
  during testing.
- Repository and documentation URLs point to the actual GitHub repository.
- The temperature aggregation selector now displays the option labels
  "Minimum", "Maximum", and "Average" instead of the raw `min`, `max`, and
  `avg` values; the labels are defined in `strings.json` (entity state
  translations) rather than being hard-coded.

### Fixed

- Non-numeric temperature values reported by a sensor are skipped with a warning
  instead of raising and aborting the aggregation of all sensors.
