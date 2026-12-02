"""Test package initializer.

Legacy unauthenticated unit tests expect super-user write access unless a test
explicitly sets IT_AUTH_MODE='enforce'. Production defaults remain fail-closed.
"""

import os

os.environ.setdefault("IT_AUTH_MODE", "superuser")
