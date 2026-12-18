# Parking Manager — МФК «Россо Рива»

Windows desktop app (Tkinter) for parking request tracking.

## Parking ranges
- Level -1: spaces 1–111
- Level -2: spaces 112–256

Only spaces with active requests are displayed:
- Green — request exists
- Yellow — vehicle arrived
- Red — overlapping requests conflict

The floor plans are read-only reference images shown from the **Справочная схема этажа** button. Add the two supplied WEBP files to `assets/` using the exact names:
- `floor-minus1-reference.webp`
- `floor-minus2-reference.webp`

## Build
GitHub Actions builds the Windows executable and Inno Setup installer on every push to main. Download `ParkingManager-Setup.exe` from the workflow run's Artifacts section or Releases after tagging a version.

## Network
Run the app on the main PC and choose server mode. On the second PC choose client mode and enter the server IP and access key. Both computers must be on the same trusted LAN/VPN. TCP port 8765 is used; do not expose it directly to the public internet.

Database: `%PROGRAMDATA%\ParkingManager\parking_data.sqlite3`.
