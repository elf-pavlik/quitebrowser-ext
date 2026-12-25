"""Expose this directory to qutebrowser's built-in extension loader.

Source this file from qutebrowser's config.py before startup finishes:

    config.source("/home/elf-pavlik/nixos/quitebrowser-ext/harper/register.py")

qutebrowser runs config.py during early initialization, before
``qutebrowser.extensions.loader.load_components()``. Extending the
``qutebrowser.components`` package path lets the regular loader discover and
import ``extensions/harper_poc.py``, including its ``@hook.init`` and
``@cmdutils.register`` decorators.

The extension directory is kept separate from the helper scripts in this
folder because the loader imports every top-level ``.py`` file it finds on the
extended package path.
"""

from pathlib import Path

import qutebrowser.components

_EXTENSION_DIR = str(Path(__file__).resolve().parent / "extensions")

if _EXTENSION_DIR not in qutebrowser.components.__path__:
    qutebrowser.components.__path__.append(_EXTENSION_DIR)
