# Local Lottie Asset Library

Each key in `manifest.json` maps to a lightweight `.json` (lottie-web) or `.lottie` (dotLottie) vector animation in this directory.

## Drop-in Replacement Rule
To replace any built-in animation with a custom LottieFiles download:
1. Download the `.json` or `.lottie` file (`< 2 MB`, ideally `< 80 KB`).
2. Save it in `motion_engine/assets/lottie/` with the filename listed in `manifest.json` (or update the filename in `manifest.json` if switching `.json` to `.lottie`).
3. No Python or HTML code changes are required.
