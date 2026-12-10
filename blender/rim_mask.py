"""Pixel bands shared by the projected material and the FBX texture exporter."""

import math

import numpy as np


DEFAULT_WIDTH = 1
MAX_WIDTH = 64
MASK_SOCKET = "Rim Mask"
DEPTH_SOCKET = "Rim Depth"
DEPTH_SCALE = 255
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


def edge_depth(coverage):
    """Encode each inner band in one byte. Zero is outside the silhouette."""
    depth = np.zeros(coverage.shape, dtype=np.uint8)
    interior = coverage
    for step in range(1, MAX_WIDTH + 1):
        if not interior.any():
            break
        inner = _interior(interior)
        depth[interior & ~inner] = step
        interior = inner
    depth[interior] = MAX_WIDTH + 1
    return depth
