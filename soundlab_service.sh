#!/bin/sh
# The app's service (g80-platform spec 30 section 10).
export PYTHONDONTWRITEBYTECODE=1
exec python "$G80_APP_DIR/lib/soundlabd.py"
