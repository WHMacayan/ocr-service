"""What happens when the AI cannot be reached (no credit, refused key, outage): nothing fails. The file stays
unread, no attempt is counted, and a later pass reads it. Meanwhile the job reads what needs no AI (Freight Booking:
the email's subject and body, by rules)."""

import logging

from app.shared.documents import extract
from app.shared.documents.ai import AiUnavailable

_logger = logging.getLogger(__name__)


class AiFallback:
    """One per pipeline pass: after the first "unavailable" the pass asks no more, the next pass tries again."""
    down = False
    reason = ""

    def read(self, raw, reading, settings):
        """``extract.read_file``'s answer, or None while the AI is unavailable. Any other error is raised: it may be
        this file's own."""
        if self.down:
            return None
        try:
            return extract.read_file(raw, reading, settings)
        except AiUnavailable as exc:
            self.down, self.reason = True, str(exc)
            _logger.warning("The AI is unavailable, so files wait for a later pass: %s", exc)
            return None
