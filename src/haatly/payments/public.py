from haatly.payments.adapters.admin_routes import router as admin_operations_router
from haatly.payments.adapters.aftercare_routes import router as aftercare_router
from haatly.payments.adapters.consumers import REFUND_CONSUMER, refund_consumer
from haatly.payments.adapters.fake import FakeRazorpay
from haatly.payments.adapters.page import router as checkout_page_router
from haatly.payments.adapters.razorpay import RazorpayHttp, razorpay_client
from haatly.payments.adapters.routes import WEBHOOK_PATH
from haatly.payments.adapters.routes import router as payments_router
from haatly.payments.adapters.settings import (
    InsecurePaymentSettingsError,
    PaymentSettings,
    ProviderKind,
)
from haatly.payments.adapters.tables import metadata as payments_metadata
from haatly.payments.adapters.unit_of_work import (
    SqlPaymentsUnitOfWork,
    SqlPaymentsUnitOfWorkFactory,
)
from haatly.payments.app.aftercare import (
    RECORD_SETTLEMENT_JOB,
    Returns,
    SellerRefunds,
    Settlements,
)
from haatly.payments.app.captures import POLL_JOB, CaptureResult, Captures, Poller, poll_task
from haatly.payments.app.checkout import (
    OPEN_PROVIDER_ORDER_JOB,
    Checkout,
    CheckoutOutcome,
    CheckoutResult,
)
from haatly.payments.app.desk import PaymentDesk
from haatly.payments.app.ports import (
    Payment,
    PaymentProvider,
    ProviderOrder,
    ProviderPayment,
    ProviderRefund,
    ProviderRejectedError,
    ProviderUnavailableError,
    RecordMissingError,
    Refund,
    ReturnStatus,
    found,
)
from haatly.payments.app.refunds import START_REFUND_JOB, RefundAsk, Refunds, on_order_changed
from haatly.payments.app.webhooks import (
    PROCESS_WEBHOOK_JOB,
    InboxStatus,
    InvalidSignatureError,
    WebhookInbox,
    WebhookWorker,
)
from haatly.payments.domain.model import (
    PaymentStatus,
    RefundStatus,
    checkout_signature_valid,
    hex_hmac,
    signature_valid,
)
from haatly.platform.public import JobHandler


def payment_job_handlers(
    checkout: Checkout, poller: Poller, refunds: Refunds, webhooks: WebhookWorker
) -> dict[str, JobHandler]:
    return {
        OPEN_PROVIDER_ORDER_JOB: checkout.open_from_job,
        POLL_JOB: poller.poll,
        START_REFUND_JOB: refunds.start,
        PROCESS_WEBHOOK_JOB: webhooks.process,
    }


__all__ = [
    "OPEN_PROVIDER_ORDER_JOB",
    "POLL_JOB",
    "PROCESS_WEBHOOK_JOB",
    "RECORD_SETTLEMENT_JOB",
    "REFUND_CONSUMER",
    "START_REFUND_JOB",
    "WEBHOOK_PATH",
    "CaptureResult",
    "Captures",
    "Checkout",
    "CheckoutOutcome",
    "CheckoutResult",
    "FakeRazorpay",
    "InboxStatus",
    "InsecurePaymentSettingsError",
    "InvalidSignatureError",
    "Payment",
    "PaymentDesk",
    "PaymentProvider",
    "PaymentSettings",
    "PaymentStatus",
    "Poller",
    "ProviderKind",
    "ProviderOrder",
    "ProviderPayment",
    "ProviderRefund",
    "ProviderRejectedError",
    "ProviderUnavailableError",
    "RazorpayHttp",
    "RecordMissingError",
    "Refund",
    "RefundAsk",
    "RefundStatus",
    "Refunds",
    "ReturnStatus",
    "Returns",
    "SellerRefunds",
    "Settlements",
    "SqlPaymentsUnitOfWork",
    "SqlPaymentsUnitOfWorkFactory",
    "WebhookInbox",
    "WebhookWorker",
    "admin_operations_router",
    "aftercare_router",
    "checkout_page_router",
    "checkout_signature_valid",
    "found",
    "hex_hmac",
    "on_order_changed",
    "payment_job_handlers",
    "payments_metadata",
    "payments_router",
    "poll_task",
    "razorpay_client",
    "refund_consumer",
    "signature_valid",
]
