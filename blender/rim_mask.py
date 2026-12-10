"""Rim-light shader inputs and the default inner band for legacy materials."""

import math

import numpy as np


DEFAULT_WIDTH = 1
MASK_SOCKET = "Rim Mask"
STRENGTH_SOCKET = "Rim Strength"
FADE_ANGLE_SOCKET = "Rim Fade Angle"
DEFAULT_FADE_ANGLE = math.radians(30)
SECTOR_ANGLE_SOCKET = "Rim Sector Angle"
DEFAULT_SECTOR_ANGLE = math.radians(30)
MIN_SECTOR_ANGLE = math.radians(1)


def _interior(coverage):
    neighbors = np.pad(coverage, 1)
    return (coverage & neighbors[:-2, 1:-1] & neighbors[2:, 1:-1]
            & neighbors[1:-1, :-2] & neighbors[1:-1, 2:])


def inner_band(coverage, width):
    """Return the pixels within width four-connected steps of the background."""
    interior = coverage
    for _ in range(width):
        if not interior.any():
            break
        interior = _interior(interior)
    return coverage & ~interior
