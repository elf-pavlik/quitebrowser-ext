"""Minimal config for testing the ActivityWatch extension in an isolated --basedir."""

from pathlib import Path

config.source(str(Path(__file__).with_name("register.py")))
config.load_autoconfig()
