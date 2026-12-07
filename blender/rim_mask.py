"""Pixel bands shared by the projected material and the FBX texture exporter."""

import math

import numpy as np


DEFAULT_WIDTH = 1
MAX_WIDTH = 64
MASK_SOCKET = "Rim Mask"
STRENGTH_SOCKET = "Rim Strength"
FADE_ANGLE_SOCKET = "Rim Fade Angle"
DEFAULT_FADE_ANGLE = math.radians(30)
SECTOR_ANGLE_SOCKET = "Rim Sector Angle"
DEFAULT_SECTOR_ANGLE = math.radians(30)
MIN_SECTOR_ANGLE = math.radians(1)


def inner_band(coverage, width):
    """Return the pixels within width four-connected steps of the background."""
    interior = coverage.copy()
    for _ in range(width):
        if not interior.any():
            break
        neighbors = np.pad(interior, 1)
        interior &= (
            neighbors[:-2, 1:-1] & neighbors[2:, 1:-1]
            & neighbors[1:-1, :-2] & neighbors[1:-1, 2:]
        )
    return coverage & ~interior
