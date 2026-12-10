"""Keep the tests independent of the developer's own pedal settings."""

import os

# The server reads these when it's imported, so clear them before any test module imports it.
# Otherwise a developer with HEADRUSH_ALLOW_WRITES=1 set for their pedal sees tests fail.
for key in [key for key in os.environ if key.startswith("HEADRUSH_")]:
    del os.environ[key]
