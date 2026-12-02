# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-02

### Added
- **NAD Sync dashboard** (Cisco ISE > NAD Sync): read-only diff of NetBox devices vs ISE Network Access Devices
  - NetBox devices missing from ISE (matched by name / virtual chassis name, then exact-IP ERS lookup)
  - ISE NADs missing from NetBox (checked against every NetBox device name, VC name and primary IP)
  - Stale in ISE: NADs whose NetBox device is decommissioning/offline
  - Name mismatches found by IP
  - Report is cached (`sync_cache_timeout`, default 900s); "Refresh from ISE" rebuilds it
- Settings `sync_netbox_statuses`, `sync_netbox_roles`, `sync_ignore_ise_prefixes`, `sync_stale_statuses`, `sync_cache_timeout`

## [0.2.0] - 2026-11-17

### Added
- `tab_weight` setting (default `9002`) to control where this plugin's tab sits on object pages, so tab order can be set in config instead of code
- `top_level_menu` setting (default `True`); set `False` to list this plugin's menu items under the shared "Plugins" menu instead of its own top-level sidebar menu

### Changed
- Plugin display name shortened to "Cisco ISE" (was "NetBox Cisco ISE") so it matches the sidebar menu label

## [0.1.11] - 2026-05-05

### Fixed

- Fix `ProgrammingError: relation "netbox_cisco_ise_ciscoise" does not exist` on NetBox 4.5+ when navigating to `/core/system/`. The unmanaged permission-anchor model is now flagged with `_netbox_private = True`, and a data migration sets `ObjectType.public = False` so NetBox's object-count loop excludes it.

## [0.1.4] - 2026-01-26

### Added

- **Virtual Chassis Support**
  - For Virtual Chassis members, NAD lookups now use the chassis name (original hostname) instead of member-specific name
  - Example: Member "switch.2" queries ISE using "switch" to find the NAD

## [0.1.3] - 2025-01-23

### Fixed

- Code formatting fixes for CI compliance

## [0.1.2] - 2025-01-23

### Changed

- Optimized database queries with `select_related()` and `prefetch_related()` for better performance

## [0.1.1] - 2025-01-22

### Fixed

- Fixed template packaging for PyPI distribution

## [0.1.0] - 2026-01-22

### Added
- Initial release
- Endpoint lookup by MAC address via ERS API
- Network Access Device (NAD) lookup by IP/hostname
- Active session data from Monitoring API
- Configurable device_mappings for tab visibility
- Settings page with connection test
- API response caching
- Support for NetBox 4.0+
