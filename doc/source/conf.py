# Configuration file for the Sphinx documentation builder.
#
# For the full list of built-in configuration values, see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html

# -- Project information -----------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#project-information

import pathlib
import re

project = 'BACpypes3'
copyright = '2023, Joel Bender'
author = 'Joel Bender'

# __version__ is single-sourced in bacpypes3/__init__.py; read it from the
# file rather than importing the package so the build doesn't need it
# installed.
_init = pathlib.Path(__file__).resolve().parents[2] / 'bacpypes3' / '__init__.py'
release = re.search(
    r'^__version__ = "([^"]+)"$', _init.read_text(), re.MULTILINE
).group(1)
version = '.'.join(release.split('.')[:2])

# -- General configuration ---------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#general-configuration

extensions = []

templates_path = ['_templates']
exclude_patterns = []



# -- Options for HTML output -------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#options-for-html-output

html_theme = 'sphinx_rtd_theme'
html_static_path = ['_static']
