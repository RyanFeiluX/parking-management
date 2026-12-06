from enum import Enum

class InvoiceStatus(str, Enum):
    PENDING = "开票等待中"
    COMPLETED = "开票已完成"
    CANCELLED = "申请已取消"
    REVERSED = "发票已冲销"

INVOICE_STATUS_LABELS = {
    InvoiceStatus.PENDING: "等待中",
    InvoiceStatus.COMPLETED: "已完成",
    InvoiceStatus.CANCELLED: "已取消",
    InvoiceStatus.REVERSED: "已冲销",
}

INVOICE_STATUS_BADGES = {
    InvoiceStatus.PENDING: "badge bg-warning",
    InvoiceStatus.COMPLETED: "badge bg-success",
    InvoiceStatus.CANCELLED: "badge bg-secondary",
    InvoiceStatus.REVERSED: "badge bg-danger",
}

INVOICE_STATUS_ROW_CLASS = {
    InvoiceStatus.CANCELLED: "text-muted",
}

INVOICE_STATUS_CHOICES = [
    (InvoiceStatus.PENDING.value, INVOICE_STATUS_LABELS[InvoiceStatus.PENDING]),
    (InvoiceStatus.COMPLETED.value, INVOICE_STATUS_LABELS[InvoiceStatus.COMPLETED]),
    (InvoiceStatus.CANCELLED.value, INVOICE_STATUS_LABELS[InvoiceStatus.CANCELLED]),
    (InvoiceStatus.REVERSED.value, INVOICE_STATUS_LABELS[InvoiceStatus.REVERSED]),
]

# Role -> Chinese display label. Display name of a user is derived from role only.
ROLE_LABELS = {
    "super_admin": "超级管理员",
    "admin": "管理员",
    "operator": "操作员",
}

ROLE_CHOICES = [
    ("super_admin", ROLE_LABELS["super_admin"]),
    ("admin", ROLE_LABELS["admin"]),
    ("operator", ROLE_LABELS["operator"]),
]

# Reserved developer super-admin account. Kept for vendor debugging; cannot be
# disabled / deleted / demoted from the user-management UI.
DEV_SUPER_ADMIN_USERNAME = "sadmin"

# Max number of admin (non-super-admin) accounts allowed on the customer side.
MAX_ADMIN_COUNT = 2

# Length of the random password generated when a new account is created.
RANDOM_PASSWORD_LENGTH = 10
