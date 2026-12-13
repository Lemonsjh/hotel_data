"""仅在选住批量采集期间共用已核对门店的会话。"""
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from functools import cache, wraps

_active = ContextVar("xuanzhu_sessions", default=None)


@contextmanager
def session_scope():
    with ExitStack() as stack:
        @cache
        def borrow(factory, cookie, hotel_code):
            return stack.enter_context(factory(cookie, hotel_code))

        token = _active.set(borrow)
        stack.callback(_active.reset, token)
        yield


def reusable(factory):
    @wraps(factory)
    def session(cookie, hotel_code):
        borrow = _active.get()
        return nullcontext(borrow(factory, cookie, hotel_code)) if borrow else factory(cookie, hotel_code)
    return session
