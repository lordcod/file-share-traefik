"""Production athlete-page pipeline for SwimTab competitions.

This package is independent from the design prototypes. Uploaded LENEX files
are parsed, validated and rendered into an atomic single-file publication.
"""

from .lenex import decode_request, parse_lenex
from .model import CompetitionSnapshot
from .renderer import build_html
from .storage import publication_location, write_page

__all__ = ['CompetitionSnapshot', 'decode_request', 'parse_lenex', 'build_html',
           'publication_location', 'write_page']
