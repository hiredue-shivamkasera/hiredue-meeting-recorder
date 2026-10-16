#!/usr/bin/env bash
# Compiles the dashboard's stylesheet. Run after editing templates or input.css; commit the output. Needs Node on the machine running it, never on the server.
set -euo pipefail
cd "$(dirname "$0")"
npx -y tailwindcss@3.4.17 -c tailwind.config.js -i input.css -o ../recorder_glue/static/app.css --minify
ls -la ../recorder_glue/static/app.css
