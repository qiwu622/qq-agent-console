"""A read-only OneBot round trip, independent from model execution."""
import asyncio
import time


async def probe_transport(context, platform_id):
    started = time.monotonic()
    try:
        platform = context.get_platform_inst(platform_id)
        if platform is None:
            return dict(connected=False, online=False, good=False, reason='platform_unavailable')
        api = platform.get_client().api
        status, login = await asyncio.wait_for(asyncio.gather(api.call_action('get_status'), api.call_action('get_login_info')), timeout=2.5)
        if not isinstance(status, dict) or not isinstance(login, dict):
            raise ValueError('Invalid OneBot status')
        return dict(connected=True, online=status.get('online') is True, good=status.get('good') is True,
                    accountId=str(login.get('user_id') or ''),
                    latencyMs=round((time.monotonic() - started) * 1000), observedAt=time.time())
    except Exception:
        return dict(connected=False, online=False, good=False, reason='status_unconfirmed', observedAt=time.time())
