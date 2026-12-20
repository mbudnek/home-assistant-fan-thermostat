# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.1] - 2026-12-19

### Fixed

- Manual actions were sometimes interpreted as being initiated by the
  thermostat and didn't trigger the manual override due to context caching.
  Manual override should now activate consistently.
- Fan speeds are compared in bands derived from the fan's `percentage_step`
  attribute, so a stepped fan (a 3-speed controller reports 0/33/66/100) no
  longer has its own quantized speed echoes mistaken for external changes.

## [1.0.0] - 2026-12-13

Initial release.
