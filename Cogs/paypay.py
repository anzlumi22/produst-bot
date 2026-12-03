import datetime
import random
import aiohttp

# プロキシを使う場合は "http://user:pass@host:port" のように設定
PROXY_URL = "http://nyhhtkhr-rotate:kplfmha5v1d2@p.webshare.io:80"

IPHONE_USER_AGENTS = [
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.7 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
]


def _get_ua() -> str:
    return random.choice(IPHONE_USER_AGENTS)


# =========================================================
# ログイン（パスワード）
# =========================================================
async def login(phoneNumber: str, password: str, uuid: str):
    headers = {
        'User-Agent': _get_ua(),
        'Accept': 'application/json, text/plain, */*',
        'Content-Type': 'application/json',
        'Origin': 'https://www.paypay.ne.jp',
        'Referer': 'https://www.paypay.ne.jp/app/account/sign-in',
    }
    payload = {
        "scope": "SIGN_IN",
        "client_uuid": f"{uuid}",
        "grant_type": "password",
        "username": phoneNumber,
        "password": password,
        "add_otp_prefix": True,
        "language": "ja",
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://www.paypay.ne.jp/app/v1/oauth/token",
            headers=headers,
            json=payload,
            proxy=PROXY_URL,
        ) as response:
            return await response.json()


# =========================================================
# ログイン（OTP）
# =========================================================
async def login_otp(set_uuid, otp, otpid, otp_pre):
    headers = {
        'User-Agent': _get_ua(),
        'Accept': 'application/json, text/plain, */*',
        'Content-Type': 'application/json',
        'Origin': 'https://www.paypay.ne.jp',
        'Referer': 'https://www.paypay.ne.jp/app/account/sign-in',
    }
    payload = {
        "scope": "SIGN_IN",
        "client_uuid": f"{set_uuid}",
        "grant_type": "otp",
        "otp_prefix": str(otp_pre),
        "otp": otp,
        "otp_reference_id": otpid,
        "username_type": "MOBILE",
        "language": "ja",
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://www.paypay.ne.jp/app/v1/oauth/token",
            headers=headers,
            json=payload,
            proxy=PROXY_URL,
        ) as response:
            login_response = await response.json()
            try:
                if login_response["response_type"] == "ErrorResponse":
                    return "ERR"
            except (KeyError, TypeError):
                return "OK"
            return None


# =========================================================
# リンク情報の確認
# =========================================================
async def check_link(cd):
    if "https://" in cd:
        cd = cd.replace("https://pay.paypay.ne.jp/", "")

    headers = {
        "Accept": "application/json, text/plain, */*",
        'User-Agent': _get_ua(),
        "Content-Type": "application/json",
    }

    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(
                f"https://www.paypay.ne.jp/app/v2/p2p-api/getP2PLinkInfo"
                f"?verificationCode={cd}",
                headers=headers,
                proxy=PROXY_URL,
            ) as response:
                response.raise_for_status()
                link_info = await response.json()
        except aiohttp.ClientError as e:
            print(f"API_REQ_EXC: {e}")
            return False

    if link_info.get("header", {}).get("resultCode") != "S0000":
        return False

    if link_info.get("payload", {}).get("orderStatus") == "PENDING":
        return link_info

    return False


# =========================================================
# リンク受け取り（送金受け取り）
# =========================================================
async def link_rev(cd: str, phoneNumber: str, password: str, uuid: str,
                   link_password: str = None):
    if "https://" in cd:
        cd = cd.replace("https://pay.paypay.ne.jp/", "")

    async with aiohttp.ClientSession() as session:
        base_headers = {
            "Accept": "application/json, text/plain, */*",
            'User-Agent': _get_ua(),
            "Content-Type": "application/json",
        }

        try:
            async with session.get(
                f"https://www.paypay.ne.jp/app/v2/p2p-api/getP2PLinkInfo"
                f"?verificationCode={cd}",
                headers=base_headers,
                proxy=PROXY_URL,
            ) as response:
                response.raise_for_status()
                link_info = await response.json()

            if link_info.get("payload", {}).get("orderStatus") != "PENDING":
                return False

            if (
                link_info.get("payload", {}).get("pendingP2PInfo", {})
                .get("isSetPasscode")
                and link_password is None
            ):
                return False

        except aiohttp.ClientError as e:
            print(f"LINK_REQ_EXC: {e}")
            return False

        login_payload = {
            "scope": "SIGN_IN",
            "client_uuid": f"{uuid}",
            "grant_type": "password",
            "username": phoneNumber,
            "password": password,
            "add_otp_prefix": True,
            "language": "ja",
        }
        login_headers = {
            'User-Agent': _get_ua(),
            'Accept': 'application/json, text/plain, */*',
            'Content-Type': 'application/json',
            'Origin': 'https://www.paypay.ne.jp',
            'Referer': 'https://pay.paypay.ne.jp/' + cd,
        }

        async with session.post(
            "https://www.paypay.ne.jp/app/v1/oauth/token",
            headers=login_headers,
            json=login_payload,
            proxy=PROXY_URL,
        ) as response:
            login_response = await response.json()
            try:
                login_response = login_response["access_token"]
            except (KeyError, TypeError):
                try:
                    login_response["otp_reference_id"]
                    return "LOGINERR"
                except (KeyError, TypeError):
                    return "LOGINERR"

        receive_payload = {
            "verificationCode": cd,
            "client_uuid": uuid,
            "requestAt": datetime.datetime.now(
                datetime.timezone(datetime.timedelta(hours=9))
            ).strftime('%Y-%m-%dT%H:%M:%S+0900'),
            "requestId": link_info["payload"]["message"]["data"]["requestId"],
            "orderId": link_info["payload"]["message"]["data"]["orderId"],
            "senderMessageId": link_info["payload"]["message"]["messageId"],
            "senderChannelUrl": link_info["payload"]["message"]["chatRoomId"],
            "iosMinimumVersion": "3.45.0",
            "androidMinimumVersion": "3.45.0",
        }
        if link_password:
            receive_payload["passcode"] = link_password

        try:
            async with session.post(
                "https://www.paypay.ne.jp/app/v2/p2p-api/acceptP2PSendMoneyLink",
                json=receive_payload,
                headers=base_headers,
                proxy=PROXY_URL,
            ) as response:
                response.raise_for_status()
                receive_data = await response.json()

            if receive_data.get("header", {}).get("resultCode") == "S0000":
                return True
            return False
        except aiohttp.ClientError as e:
            print(f"REVERR: {e}")
            return False


# =========================================================
# 残高取得
# =========================================================
async def get_balance(phoneNumber: str, password: str, uuid: str):
    async with aiohttp.ClientSession() as session:
        login_payload = {
            "scope": "SIGN_IN",
            "client_uuid": f"{uuid}",
            "grant_type": "password",
            "username": phoneNumber,
            "password": password,
            "add_otp_prefix": True,
            "language": "ja",
        }
        login_headers = {
            'User-Agent': _get_ua(),
            'Accept': 'application/json, text/plain, */*',
            'Content-Type': 'application/json',
            'Origin': 'https://www.paypay.ne.jp',
            'Referer': 'https://www.paypay.ne.jp/app/account/sign-in',
        }

        try:
            async with session.post(
                "https://www.paypay.ne.jp/app/v1/oauth/token",
                headers=login_headers,
                json=login_payload,
                proxy=PROXY_URL,
            ) as response:
                login_response = await response.json()
                access_token = login_response.get("access_token")
                if not access_token:
                    return None
        except aiohttp.ClientError as e:
            print(f"LOGIN_EXC: {e}")
            return None

        balance_headers = {
            "Accept": "application/json, text/plain, */*",
            'User-Agent': _get_ua(),
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token}",
        }

        try:
            async with session.get(
                "https://www.paypay.ne.jp/app/v2/wallet/getBalance",
                headers=balance_headers,
                proxy=PROXY_URL,
            ) as response:
                response.raise_for_status()
                return await response.json()
        except aiohttp.ClientError as e:
            print(f"BALANCE_EXC: {e}")
            return None
