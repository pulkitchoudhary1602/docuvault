"""What the audit log records."""

from enum import StrEnum


class Action(StrEnum):
    DOCUMENT_UPLOADED = "document.uploaded"
    DOCUMENT_RENAMED = "document.renamed"
    DOCUMENT_DELETED = "document.deleted"
    DOCUMENT_DOWNLOADED = "document.downloaded"
    DOCUMENT_VIEWED = "document.viewed"  # shown in the browser
    DOCUMENT_PROCESSED = "document.processed"
    DOCUMENT_FAILED = "document.failed"
    DOCUMENT_REPROCESS_REQUESTED = "document.reprocess_requested"
    SHARE_ADDED = "share.added"
    SHARE_CHANGED = "share.changed"
    SHARE_REMOVED = "share.removed"
    SHARE_LEFT = "share.left"
    LINK_ENABLED = "link.enabled"
    LINK_REGENERATED = "link.regenerated"
    LINK_DISABLED = "link.disabled"
    LINK_DOWNLOADED = "link.downloaded"
    LINK_VIEWED = "link.viewed"
