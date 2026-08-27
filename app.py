import os
import time
import uuid
import threading
import asyncio
import sys
import json
from pathlib import Path
from ctypes import *
from urllib3.exceptions import InsecureRequestWarning

import requests
import urllib3
from requests.auth import HTTPBasicAuth, HTTPDigestAuth
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from PIL import Image
import uvicorn

# =========================================================
# CONFIG
# =========================================================
def resolve_sdk_lib_path() -> str:
    configured_path = os.getenv("HIKVISION_SDK_LIB") or os.getenv("HCNETSDK_LIB_PATH")
    candidates = []
    if configured_path:
        candidates.append(Path(configured_path))

    desktop = Path.home() / "Desktop"
    candidates.extend([
        desktop / "EN-HCNetSDKV6.1.9.4_build20220412_win64" / "EN-HCNetSDKV6.1.9.4_build20220412_win64" / "lib",
        desktop / "EN-HCNetSDKV6.1.9.4_build20220412_win64" / "lib",
        Path(r"C:\Users\User\Desktop\EN-HCNetSDKV6.1.9.4_build20220412_win64\EN-HCNetSDKV6.1.9.4_build20220412_win64\lib"),
    ])

    for candidate in candidates:
        if (candidate / "HCNetSDK.dll").is_file():
            return str(candidate)

    checked = "\n".join(str(candidate) for candidate in candidates)
    raise RuntimeError(
        "HCNetSDK.dll was not found. Set HIKVISION_SDK_LIB to the SDK lib folder. Checked:\n"
        f"{checked}"
    )


DLL_PATH = resolve_sdk_lib_path()
UPLOAD_DIR = "uploads"
BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:9000/api/hikcentral").rstrip("/")
BACKEND_BRIDGE_TOKEN = (
    os.getenv("BACKEND_BRIDGE_TOKEN")
    or os.getenv("HIKVISION_BRIDGE_TOKEN")
    or os.getenv("HIKCENTRAL_BRIDGE_TOKEN")
    or "local-kpp-bridge-token"
)
BACKEND_ADMIN_TOKEN = os.getenv("BACKEND_ADMIN_TOKEN")
BACKEND_EVENT_TIMEOUT = float(os.getenv("BACKEND_EVENT_TIMEOUT", "10"))
DEFAULT_ATTENDANCE_DIRECTION = os.getenv("DEFAULT_ATTENDANCE_DIRECTION", "CHECK_IN")
DB_CONFIG = {
    "host": os.getenv("POSTGRES_HOST", "localhost"),
    "port": int(os.getenv("POSTGRES_PORT", "5432")),
    "dbname": os.getenv("POSTGRES_DB", "kpp"),
    "user": os.getenv("POSTGRES_USER", "postgres"),
    "password": os.getenv("POSTGRES_PASSWORD", "Mirjalol13"),
}

os.makedirs(UPLOAD_DIR, exist_ok=True)
urllib3.disable_warnings(category=InsecureRequestWarning)

# =========================================================
# LOAD HIKVISION SDK
# =========================================================
if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

os.add_dll_directory(DLL_PATH)
os.add_dll_directory(os.path.join(DLL_PATH, "HCNetSDKCom"))
os.environ["PATH"] = DLL_PATH + os.pathsep + os.environ.get("PATH", "")

sdk = WinDLL(os.path.join(DLL_PATH, "HCNetSDK.dll"))

BOOL = c_int

sdk.NET_DVR_Init.restype = BOOL
sdk.NET_DVR_GetLastError.restype = c_uint
sdk.NET_DVR_Cleanup.restype = BOOL
sdk.NET_DVR_Logout.argtypes = [c_long]
sdk.NET_DVR_Logout.restype = BOOL

# =========================================================
# HIKVISION STRUCTS
# =========================================================
class NET_DVR_DEVICEINFO_V30(Structure):
    _fields_ = [
        ("sSerialNumber", c_byte * 48),
        ("byAlarmInPortNum", c_byte),
        ("byAlarmOutPortNum", c_byte),
        ("byDiskNum", c_byte),
        ("byDVRType", c_byte),
        ("byChanNum", c_byte),
        ("byStartChan", c_byte),
        ("byAudioChanNum", c_byte),
        ("byIPChanNum", c_byte),
        ("byZeroChanNum", c_byte),
        ("byMainProto", c_byte),
        ("bySubProto", c_byte),
        ("bySupport", c_byte),
        ("bySupport1", c_byte),
        ("bySupport2", c_byte),
        ("wDevType", c_ushort),
        ("bySupport3", c_byte),
        ("byMultiStreamProto", c_byte),
        ("byStartDChan", c_byte),
        ("byStartDTalkChan", c_byte),
        ("byHighDChanNum", c_byte),
        ("bySupport4", c_byte),
        ("byLanguageType", c_byte),
        ("byVoiceInChanNum", c_byte),
        ("byStartVoiceInChanNo", c_byte),
        ("byRes3", c_byte * 2),
        ("byMirrorChanNum", c_byte),
        ("wStartMirrorChanNo", c_ushort),
        ("byRes2", c_byte * 2),
    ]


class NET_DVR_DEVICEINFO_V40(Structure):
    _fields_ = [
        ("struDeviceV30", NET_DVR_DEVICEINFO_V30),
        ("bySupportLock", c_byte),
        ("byRetryLoginTime", c_byte),
        ("byPasswordLevel", c_byte),
        ("byProxyType", c_byte),
        ("dwSurplusLockTime", c_uint),
        ("byCharEncodeType", c_byte),
        ("bySupportDev5", c_byte),
        ("bySupport", c_byte),
        ("byLoginMode", c_byte),
        ("dwOEMCode", c_uint),
        ("iResidualValidity", c_int),
        ("byResidualValidity", c_byte),
        ("bySingleStartDTalkChan", c_byte),
        ("bySingleDTalkChanNums", c_byte),
        ("byPassWordResetLevel", c_byte),
        ("bySupportStreamEncrypt", c_byte),
        ("byMarketType", c_byte),
        ("byRes2", c_byte * 238),
    ]


class NET_DVR_USER_LOGIN_INFO(Structure):
    _fields_ = [
        ("sDeviceAddress", c_char * 129),
        ("byUseTransport", c_byte),
        ("wPort", c_ushort),
        ("sUserName", c_char * 64),
        ("sPassword", c_char * 64),
        ("cbLoginResult", c_void_p),
        ("pUser", c_void_p),
        ("bUseAsynLogin", BOOL),
        ("byProxyType", c_byte),
        ("byUseUTCTime", c_byte),
        ("byLoginMode", c_byte),
        ("byHttps", c_byte),
        ("iProxyID", c_int),
        ("byVerifyMode", c_byte),
        ("byRes3", c_byte * 119),
    ]


sdk.NET_DVR_Login_V40.argtypes = [
    POINTER(NET_DVR_USER_LOGIN_INFO),
    POINTER(NET_DVR_DEVICEINFO_V40),
]
sdk.NET_DVR_Login_V40.restype = c_long

NET_DVR_SET_CARD = 2561
NET_DVR_SET_FACE = 2567
NET_SDK_CONFIG_STATUS_SUCCESS = 1000
NET_SDK_CONFIG_STATUS_NEEDWAIT = 1001
NET_SDK_CONFIG_STATUS_FINISH = 1002
NET_SDK_CONFIG_STATUS_FAILED = 1003
NET_SDK_CONFIG_STATUS_EXCEPTION = 1004
ACS_CARD_NO_LEN = 32
ERROR_MSG_LEN = 32
MAX_DOOR_NUM_256 = 256
MAX_GROUP_NUM_128 = 128
CARD_PASSWORD_LEN = 8
NAME_LEN = 32


SDK_ERROR_MESSAGES = {
    1: "Wrong username/password, or password was empty.",
    7: "Device connection failed. Check IP, SDK port, and network.",
    17: "SDK parameter error.",
    153: "User is locked on the Hikvision device. Wait for the lock timeout or unlock the user on the device/web admin.",
}


def sdk_error_message(error_code: int) -> str:
    message = SDK_ERROR_MESSAGES.get(error_code)
    if message:
        return f"SDK Error: {error_code} ({message})"
    return f"SDK Error: {error_code}"


class NET_DVR_TIME_EX(Structure):
    _fields_ = [
        ("wYear", c_ushort),
        ("byMonth", c_ubyte),
        ("byDay", c_ubyte),
        ("byHour", c_ubyte),
        ("byMinute", c_ubyte),
        ("bySecond", c_ubyte),
        ("byRes", c_ubyte),
    ]


class NET_DVR_VALID_PERIOD_CFG(Structure):
    _fields_ = [
        ("byEnable", c_ubyte),
        ("byBeginTimeFlag", c_ubyte),
        ("byEnableTimeFlag", c_ubyte),
        ("byTimeDurationNo", c_ubyte),
        ("struBeginTime", NET_DVR_TIME_EX),
        ("struEndTime", NET_DVR_TIME_EX),
        ("byTimeType", c_ubyte),
        ("byRes2", c_ubyte * 31),
    ]


class NET_DVR_CARD_COND(Structure):
    _fields_ = [
        ("dwSize", c_uint),
        ("dwCardNum", c_uint),
        ("byRes", c_ubyte * 64),
    ]


class NET_DVR_CARD_RECORD(Structure):
    _fields_ = [
        ("dwSize", c_uint),
        ("byCardNo", c_ubyte * ACS_CARD_NO_LEN),
        ("byCardType", c_ubyte),
        ("byLeaderCard", c_ubyte),
        ("byUserType", c_ubyte),
        ("byRes1", c_ubyte),
        ("byDoorRight", c_ubyte * MAX_DOOR_NUM_256),
        ("struValid", NET_DVR_VALID_PERIOD_CFG),
        ("byBelongGroup", c_ubyte * MAX_GROUP_NUM_128),
        ("byCardPassword", c_ubyte * CARD_PASSWORD_LEN),
        ("wCardRightPlan", c_ushort * MAX_DOOR_NUM_256),
        ("dwMaxSwipeTimes", c_uint),
        ("dwSwipeTimes", c_uint),
        ("dwEmployeeNo", c_uint),
        ("byName", c_ubyte * NAME_LEN),
        ("dwCardRight", c_uint),
        ("byRes", c_ubyte * 256),
    ]


class NET_DVR_CARD_STATUS(Structure):
    _fields_ = [
        ("dwSize", c_uint),
        ("byCardNo", c_ubyte * ACS_CARD_NO_LEN),
        ("dwErrorCode", c_uint),
        ("byStatus", c_ubyte),
        ("byRes", c_ubyte * 23),
    ]


class NET_DVR_FACE_COND(Structure):
    _fields_ = [
        ("dwSize", c_uint),
        ("byCardNo", c_ubyte * ACS_CARD_NO_LEN),
        ("dwFaceNum", c_uint),
        ("dwEnableReaderNo", c_uint),
        ("byRes", c_ubyte * 124),
    ]


class NET_DVR_FACE_RECORD(Structure):
    _fields_ = [
        ("dwSize", c_uint),
        ("byCardNo", c_ubyte * ACS_CARD_NO_LEN),
        ("dwFaceLen", c_uint),
        ("pFaceBuffer", c_void_p),
        ("byRes", c_ubyte * 128),
    ]


class NET_DVR_FACE_STATUS(Structure):
    _fields_ = [
        ("dwSize", c_uint),
        ("byCardNo", c_ubyte * ACS_CARD_NO_LEN),
        ("byErrorMsg", c_ubyte * ERROR_MSG_LEN),
        ("dwReaderNo", c_uint),
        ("byRecvStatus", c_ubyte),
        ("byRes", c_ubyte * 131),
    ]


sdk.NET_DVR_StartRemoteConfig.argtypes = [
    c_long,
    c_uint,
    c_void_p,
    c_uint,
    c_void_p,
    c_void_p,
]
sdk.NET_DVR_StartRemoteConfig.restype = c_long

sdk.NET_DVR_SendWithRecvRemoteConfig.argtypes = [
    c_long,
    c_void_p,
    c_uint,
    c_void_p,
    c_uint,
    POINTER(c_uint),
]
sdk.NET_DVR_SendWithRecvRemoteConfig.restype = c_long

sdk.NET_DVR_StopRemoteConfig.argtypes = [c_long]
sdk.NET_DVR_StopRemoteConfig.restype = BOOL

# =========================================================
# REQUEST MODELS
# =========================================================
class ConnectRequest(BaseModel):
    ip: str
    port: int = 8000
    username: str
    password: str


class VerifyRequest(BaseModel):
    person_id: str | None = None
    person_name: str | None = None
    device_ip: str | None = None
    result: str = "verified"
    method: str = "face"
    event_id: str | None = None
    event_type: str | None = None
    direction: str | None = None
    access_point_id: str | None = None
    hikcentral_point_id: str | None = None
    card_no: str | None = None
    message: str | None = None
    raw: dict | None = None


# =========================================================
# HIKVISION SERVICE
# =========================================================
class HikvisionService:
    def __init__(self):
        self.lock = threading.RLock()
        self.initialized = False
        self.user_id = -1
        self.connected = False
        self.device_ip = None
        self.device_port = None
        self.username = None
        self.password = None
        self.last_error = 0
        self.connected_at = None

    def init_sdk(self):
        with self.lock:
            if self.initialized:
                return True

            ok = sdk.NET_DVR_Init()
            if not ok:
                self.last_error = sdk.NET_DVR_GetLastError()
                return False

            self.initialized = True
            return True

    def get_last_error(self):
        self.last_error = sdk.NET_DVR_GetLastError()
        return self.last_error

    def connect(
        self,
        ip: str,
        port: int,
        username: str,
        password: str
    ):
        with self.lock:
            if not password and not (self.connected and self.user_id >= 0):
                raise RuntimeError("Password is required for SDK login")

            if (
                self.connected
                and self.user_id >= 0
                and self.device_ip == ip
                and self.device_port == port
                and self.username == username
                and not password
            ):
                return {
                    "ok": True,
                    "message": "Already connected",
                    "user_id": self.user_id,
                    "ip": self.device_ip,
                    "port": self.device_port,
                    "username": self.username,
                    "connected_at": self.connected_at,
                }

            if not self.initialized:
                ok = self.init_sdk()
                if not ok:
                    raise RuntimeError(f"SDK init failed. Error: {self.last_error}")

            login = NET_DVR_USER_LOGIN_INFO()
            login.sDeviceAddress = ip.encode("utf-8")
            login.byUseTransport = 0
            login.wPort = port
            login.sUserName = username.encode("utf-8")
            login.sPassword = password.encode("utf-8")
            login.cbLoginResult = None
            login.pUser = None
            login.bUseAsynLogin = 0
            login.byProxyType = 0
            login.byUseUTCTime = 0
            login.byLoginMode = 0
            login.byHttps = 0
            login.iProxyID = 0
            login.byVerifyMode = 0
            login.byRes3 = (c_byte * 119)(*([0] * 119))

            device_info = NET_DVR_DEVICEINFO_V40()

            user_id = sdk.NET_DVR_Login_V40(byref(login), byref(device_info))

            if user_id < 0:
                err = self.get_last_error()
                raise RuntimeError(f"Login failed. {sdk_error_message(err)}")

            if self.connected and self.user_id >= 0:
                sdk.NET_DVR_Logout(self.user_id)

            self.user_id = user_id
            self.connected = True
            self.device_ip = ip
            self.device_port = port
            self.username = username
            self.password = password
            self.connected_at = time.strftime("%Y-%m-%d %H:%M:%S")

            return {
                "ok": True,
                "message": "Connected successfully",
                "user_id": self.user_id,
                "ip": self.device_ip,
                "port": self.device_port,
                "username": self.username,
                "connected_at": self.connected_at,
            }

    def disconnect(self):
        with self.lock:
            if self.user_id >= 0:
                sdk.NET_DVR_Logout(self.user_id)

            self.user_id = -1
            self.connected = False
            self.device_ip = None
            self.device_port = None
            self.username = None
            self.password = None
            self.connected_at = None

            return {
                "ok": True,
                "message": "Disconnected"
            }

    def reset_sdk(self):
        with self.lock:
            if self.user_id >= 0:
                sdk.NET_DVR_Logout(self.user_id)
                self.user_id = -1

            if self.initialized:
                sdk.NET_DVR_Cleanup()

            self.initialized = False
            self.connected = False
            self.device_ip = None
            self.device_port = None
            self.username = None
            self.password = None
            self.connected_at = None
            self.last_error = 0

            ok = self.init_sdk()
            if not ok:
                raise RuntimeError(f"SDK reset failed. {sdk_error_message(self.last_error)}")

            return {
                "ok": True,
                "message": "Local SDK session reset. If the device says user locked, wait/unlock it on the device before connecting again."
            }

    def status(self):
        return {
            "initialized": self.initialized,
            "connected": self.connected,
            "user_id": self.user_id,
            "ip": self.device_ip,
            "port": self.device_port,
            "username": self.username,
            "connected_at": self.connected_at,
            "last_error": self.last_error,
            "backend": {
                "url": BACKEND_URL,
                "event_url": backend_event_url(),
                "bridge_token_configured": bool(BACKEND_BRIDGE_TOKEN),
                "admin_token_configured": bool(BACKEND_ADMIN_TOKEN),
            },
        }

    def cleanup(self):
        with self.lock:
            if self.user_id >= 0:
                sdk.NET_DVR_Logout(self.user_id)
                self.user_id = -1

            if self.initialized:
                sdk.NET_DVR_Cleanup()
                self.initialized = False

            self.connected = False


hik = HikvisionService()
app = FastAPI(title="Hikvision Bridge")

people_lock = threading.RLock()


def get_db_driver():
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
    except ImportError as exc:
        raise RuntimeError(
            "Postgres driver is missing. Install it with: python -m pip install psycopg2-binary"
        ) from exc
    return psycopg2, RealDictCursor


def db_connect():
    psycopg2, RealDictCursor = get_db_driver()
    return psycopg2.connect(**DB_CONFIG, cursor_factory=RealDictCursor)


def init_db():
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS people (
                    person_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    photo_path TEXT NOT NULL,
                    photo_url TEXT,
                    validation JSONB NOT NULL DEFAULT '{}'::jsonb,
                    enrollment JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS verification_events (
                    event_id TEXT PRIMARY KEY,
                    person_id TEXT NOT NULL,
                    name TEXT,
                    photo_url TEXT,
                    result TEXT NOT NULL,
                    method TEXT NOT NULL,
                    device_ip TEXT,
                    received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )


def row_to_dict(row):
    if row is None:
        return None

    item = dict(row)
    for key in ("created_at", "updated_at", "received_at"):
        value = item.get(key)
        if value is not None and not isinstance(value, str):
            item[key] = value.strftime("%Y-%m-%d %H:%M:%S")
    return item


# =========================================================
# REAL FACE UPLOAD HELPER
# =========================================================
def validate_image_file(save_path: str, original_name: str, content_type: str, content: bytes):
    img = Image.open(save_path)
    width, height = img.size
    format_name = img.format

    checks = {
        "is_image": True,
        "not_empty": True,
        "min_size_ok": width >= 100 and height >= 100,
        "max_size_ok": width <= 4000 and height <= 4000,
    }

    accepted = all(checks.values())

    return {
        "ok": accepted,
        "message": "Image accepted for bridge testing" if accepted else "Image uploaded but failed one or more checks",
        "original_name": original_name,
        "saved_name": os.path.basename(save_path),
        "saved_path": save_path,
        "content_type": content_type,
        "format": format_name,
        "width": width,
        "height": height,
        "size_kb": round(len(content) / 1024, 2),
        "checks": checks
    }


def save_uploaded_image(file_name: str, content: bytes) -> str:
    ext = os.path.splitext(file_name)[1].lower() if file_name else ".jpg"
    if ext not in [".jpg", ".jpeg", ".png", ".bmp", ".webp"]:
        ext = ".jpg"


    unique_name = f"{uuid.uuid4()}{ext}"
    save_path = os.path.join(UPLOAD_DIR, unique_name)

    with open(save_path, "wb") as f:
        f.write(content)

    return save_path


def prepare_face_image_for_device(image_path: str) -> str:
    return prepare_face_image_variant(image_path, max_side=1024, quality=88)


def prepare_face_image_variant(image_path: str, max_side: int, quality: int) -> str:
    with Image.open(image_path) as img:
        img.load()

        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")

        width, height = img.size
        if width > max_side or height > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

        prepared_name = f"{uuid.uuid4()}.jpg"
        prepared_path = os.path.join(UPLOAD_DIR, prepared_name)
        img.save(prepared_path, format="JPEG", quality=quality, optimize=True)
        return prepared_path


def set_c_byte_array(target, value: bytes):
    max_len = len(target)
    data = value[:max_len - 1]
    for i in range(max_len):
        target[i] = 0
    for i, byte in enumerate(data):
        target[i] = byte


def c_byte_array_to_text(value) -> str:
    raw = bytes(value)
    raw = raw.split(b"\x00", 1)[0]
    return raw.decode("utf-8", errors="ignore").strip()


def public_upload_url(path: str | None) -> str | None:
    if not path:
        return None
    return f"/uploads/{os.path.basename(path)}"


def backend_headers():
    headers = {"Content-Type": "application/json"}
    if BACKEND_BRIDGE_TOKEN:
        headers["X-Bridge-Token"] = BACKEND_BRIDGE_TOKEN
    elif BACKEND_ADMIN_TOKEN:
        headers["Authorization"] = f"Bearer {BACKEND_ADMIN_TOKEN}"
    return headers


def backend_event_url():
    if BACKEND_BRIDGE_TOKEN:
        return f"{BACKEND_URL}/attendance/bridge/events"
    return f"{BACKEND_URL}/attendance/events"


def backend_people_url():
    if BACKEND_BRIDGE_TOKEN:
        return f"{BACKEND_URL}/people/bridge"
    return f"{BACKEND_URL}/people"


def normalize_backend_event_type(result: str | None, method: str | None, requested_type: str | None = None) -> str:
    if requested_type:
        return requested_type.upper()

    normalized_result = (result or "").lower()
    normalized_method = (method or "").lower()

    if normalized_result in ("denied", "failed", "rejected", "not_recognized", "unknown"):
        return "FACE_NOT_RECOGNIZED" if normalized_method in ("face", "simulated") else "ACCESS_DENIED"

    if normalized_method in ("face", "simulated"):
        return "FACE_RECOGNIZED"

    return "ACCESS_GRANTED"


def forward_event_to_backend(event: dict, raw_payload: dict | None = None):
    if not BACKEND_BRIDGE_TOKEN and not BACKEND_ADMIN_TOKEN:
        return {
            "ok": False,
            "skipped": True,
            "message": "Backend forwarding skipped. Set BACKEND_BRIDGE_TOKEN or BACKEND_ADMIN_TOKEN.",
        }

    success = str(event.get("result") or "").lower() not in ("denied", "failed", "rejected", "not_recognized", "unknown")
    payload = {
        "hikcentral_event_id": event.get("event_id"),
        "event_type": normalize_backend_event_type(event.get("result"), event.get("method"), event.get("event_type")),
        "credential_type": "FACE" if (event.get("method") in (None, "face", "simulated")) else "UNKNOWN",
        "direction": event.get("direction") or DEFAULT_ATTENDANCE_DIRECTION,
        "event_time": event.get("received_at"),
        "person_external_id": event.get("person_id"),
        "person_id": event.get("person_id"),
        "employee_no": event.get("person_id"),
        "person_name": event.get("name"),
        "card_no": event.get("card_no") or event.get("person_id"),
        "success": success,
        "message": event.get("message") or event.get("result"),
        "device_ip": event.get("device_ip"),
        "access_point_id": event.get("access_point_id"),
        "hikcentral_point_id": event.get("hikcentral_point_id"),
        "raw": raw_payload or event,
    }

    try:
        response = requests.post(
            backend_event_url(),
            headers=backend_headers(),
            data=json.dumps(payload),
            timeout=BACKEND_EVENT_TIMEOUT,
        )
        try:
            response_body = response.json()
        except ValueError:
            response_body = response.text

        return {
            "ok": response.ok,
            "status_code": response.status_code,
            "url": backend_event_url(),
            "response": response_body,
        }
    except requests.exceptions.RequestException as exc:
        return {
            "ok": False,
            "status_code": 0,
            "url": backend_event_url(),
            "error": str(exc),
        }


def forward_person_to_backend(person: dict, enrollment: dict | None = None):
    if not BACKEND_BRIDGE_TOKEN and not BACKEND_ADMIN_TOKEN:
        return {
            "ok": False,
            "skipped": True,
            "message": "Backend person sync skipped. Set BACKEND_BRIDGE_TOKEN or BACKEND_ADMIN_TOKEN.",
        }

    payload = {
        "person_id": person.get("person_id"),
        "id_number": person.get("person_id"),
        "employee_no": person.get("person_id"),
        "hikcentral_person_id": person.get("person_id"),
        "hikcentral_employee_no": person.get("person_id"),
        "name": person.get("name"),
        "full_name": person.get("name"),
        "photo_url": person.get("photo_url"),
        "image_url": person.get("photo_url"),
        "face_status": "ACTIVE" if enrollment and enrollment.get("ok") else "PENDING",
        "raw": {
            "person": person,
            "enrollment": enrollment,
        },
    }

    try:
        response = requests.post(
            backend_people_url(),
            headers=backend_headers(),
            data=json.dumps(payload),
            timeout=BACKEND_EVENT_TIMEOUT,
        )
        try:
            response_body = response.json()
        except ValueError:
            response_body = response.text

        return {
            "ok": response.ok,
            "status_code": response.status_code,
            "url": backend_people_url(),
            "response": response_body,
        }
    except requests.exceptions.RequestException as exc:
        return {
            "ok": False,
            "status_code": 0,
            "url": backend_people_url(),
            "error": str(exc),
        }


def find_person(person_id: str):
    with people_lock:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT person_id, name, photo_path, photo_url, validation, enrollment,
                           created_at, updated_at
                    FROM people
                    WHERE person_id = %s
                    """,
                    (person_id,)
                )
                return row_to_dict(cur.fetchone())
    return None


def upsert_person_record(person_id: str, name: str, image_path: str, validation: dict, enrollment: dict | None = None):
    payload = {
        "person_id": person_id,
        "name": name or person_id,
        "photo_path": image_path,
        "photo_url": public_upload_url(image_path),
        "validation": validation,
        "enrollment": enrollment or {"ok": None, "message": "Saved locally, not sent to device"},
    }

    with people_lock:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO people (
                        person_id, name, photo_path, photo_url, validation, enrollment,
                        created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT (person_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        photo_path = EXCLUDED.photo_path,
                        photo_url = EXCLUDED.photo_url,
                        validation = EXCLUDED.validation,
                        enrollment = EXCLUDED.enrollment,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING person_id, name, photo_path, photo_url, validation, enrollment,
                              created_at, updated_at
                    """,
                    (
                        payload["person_id"],
                        payload["name"],
                        payload["photo_path"],
                        payload["photo_url"],
                        json.dumps(payload["validation"]),
                        json.dumps(payload["enrollment"]),
                    )
                )
                return row_to_dict(cur.fetchone())


def add_verification_event(
    person_id: str | None,
    result: str = "verified",
    method: str = "face",
    device_ip: str | None = None,
    person_name: str | None = None,
    event_id: str | None = None,
    event_type: str | None = None,
    direction: str | None = None,
    access_point_id: str | None = None,
    hikcentral_point_id: str | None = None,
    card_no: str | None = None,
    message: str | None = None,
    raw: dict | None = None,
):
    final_person_id = person_id or card_no or f"unknown-{str(uuid.uuid4())[:8]}"
    person = find_person(final_person_id)
    event = {
        "event_id": event_id or str(uuid.uuid4())[:8],
        "person_id": final_person_id,
        "name": person_name or (person["name"] if person else None),
        "photo_url": person["photo_url"] if person else None,
        "result": result,
        "method": method,
        "device_ip": device_ip or hik.device_ip,
        "received_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "event_type": event_type,
        "direction": direction,
        "access_point_id": access_point_id,
        "hikcentral_point_id": hikcentral_point_id,
        "card_no": card_no,
        "message": message,
    }
    with people_lock:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO verification_events (
                        event_id, person_id, name, photo_url, result, method, device_ip, received_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    RETURNING event_id, person_id, name, photo_url, result, method, device_ip, received_at
                    """,
                    (
                        event["event_id"],
                        event["person_id"],
                        event["name"],
                        event["photo_url"],
                        event["result"],
                        event["method"],
                        event["device_ip"],
                    )
                )
                saved_event = row_to_dict(cur.fetchone())

    backend_result = forward_event_to_backend({**event, **saved_event}, raw_payload=raw)
    saved_event["backend"] = backend_result
    return saved_event


def make_sdk_time(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0):
    sdk_time = NET_DVR_TIME_EX()
    sdk_time.wYear = year
    sdk_time.byMonth = month
    sdk_time.byDay = day
    sdk_time.byHour = hour
    sdk_time.byMinute = minute
    sdk_time.bySecond = second
    return sdk_time


def ensure_card_on_device_sdk(user_id: int, card_no: str, name: str | None = None, timeout_seconds: int = 30):
    card_bytes = card_no.encode("utf-8")

    cond = NET_DVR_CARD_COND()
    cond.dwSize = sizeof(NET_DVR_CARD_COND)
    cond.dwCardNum = 1

    handle = sdk.NET_DVR_StartRemoteConfig(
        user_id,
        NET_DVR_SET_CARD,
        byref(cond),
        sizeof(cond),
        None,
        None
    )
    if handle < 0:
        err = sdk.NET_DVR_GetLastError()
        return {
            "ok": False,
            "protocol": "sdk",
            "error": f"NET_DVR_StartRemoteConfig(NET_DVR_SET_CARD) failed. SDK Error: {err}",
            "sdk_error": err,
        }

    record = NET_DVR_CARD_RECORD()
    record.dwSize = sizeof(NET_DVR_CARD_RECORD)
    set_c_byte_array(record.byCardNo, card_bytes)
    record.byCardType = 1
    record.byUserType = 1
    record.byDoorRight[0] = 1
    record.wCardRightPlan[0] = 1
    record.dwEmployeeNo = int(card_no) if card_no.isdigit() and int(card_no) <= 0xFFFFFFFF else 0
    set_c_byte_array(record.byName, (name or card_no).encode("utf-8"))
    record.struValid.byEnable = 1
    record.struValid.struBeginTime = make_sdk_time(2024, 1, 1)
    record.struValid.struEndTime = make_sdk_time(2037, 12, 31, 23, 59, 59)

    status = NET_DVR_CARD_STATUS()
    status.dwSize = sizeof(NET_DVR_CARD_STATUS)
    out_len = c_uint(0)
    attempts = []
    started_at = time.time()

    try:
        while True:
            result = sdk.NET_DVR_SendWithRecvRemoteConfig(
                handle,
                byref(record),
                sizeof(record),
                byref(status),
                sizeof(status),
                byref(out_len)
            )

            attempt = {
                "sdk_status": result,
                "out_len": out_len.value,
                "card_no": c_byte_array_to_text(status.byCardNo),
                "device_error_code": status.dwErrorCode,
                "status": status.byStatus,
            }
            attempts.append(attempt)

            if result == NET_SDK_CONFIG_STATUS_SUCCESS:
                ok = status.byStatus == 1
                return {
                    "ok": ok,
                    "protocol": "sdk",
                    "message": "Card/person record ready" if ok else "Device rejected card/person record",
                    "card_no": card_no,
                    "attempts": attempts,
                    "device_status": attempt,
                    "error": None if ok else f"Card status={status.byStatus}, device_error_code={status.dwErrorCode}",
                }

            if result == NET_SDK_CONFIG_STATUS_NEEDWAIT:
                if time.time() - started_at > timeout_seconds:
                    return {
                        "ok": False,
                        "protocol": "sdk",
                        "error": f"SDK card setup timed out after {timeout_seconds} seconds",
                        "card_no": card_no,
                        "attempts": attempts,
                    }
                time.sleep(0.2)
                continue

            if result in (NET_SDK_CONFIG_STATUS_FINISH, NET_SDK_CONFIG_STATUS_FAILED, NET_SDK_CONFIG_STATUS_EXCEPTION):
                return {
                    "ok": False,
                    "protocol": "sdk",
                    "error": f"SDK card setup ended with status {result}",
                    "card_no": card_no,
                    "attempts": attempts,
                    "device_status": attempt,
                }

            if result < 0:
                err = sdk.NET_DVR_GetLastError()
                return {
                    "ok": False,
                    "protocol": "sdk",
                    "error": f"NET_DVR_SendWithRecvRemoteConfig for card failed. SDK Error: {err}",
                    "sdk_error": err,
                    "card_no": card_no,
                    "attempts": attempts,
                }

            return {
                "ok": False,
                "protocol": "sdk",
                "error": f"Unexpected SDK card setup status {result}",
                "card_no": card_no,
                "attempts": attempts,
                "device_status": attempt,
            }
    finally:
        sdk.NET_DVR_StopRemoteConfig(handle)


def send_face_record_to_device_sdk(
    handle: int,
    card_no: str,
    card_bytes: bytes,
    image_bytes: bytes,
    prepared_image_path: str,
    timeout_seconds: int
):
    image_buffer = (c_ubyte * len(image_bytes)).from_buffer_copy(image_bytes)
    record = NET_DVR_FACE_RECORD()
    record.dwSize = sizeof(NET_DVR_FACE_RECORD)
    set_c_byte_array(record.byCardNo, card_bytes)
    record.dwFaceLen = len(image_bytes)
    record.pFaceBuffer = cast(image_buffer, c_void_p).value

    status = NET_DVR_FACE_STATUS()
    status.dwSize = sizeof(NET_DVR_FACE_STATUS)
    out_len = c_uint(0)
    attempts = []
    started_at = time.time()

    while True:
        result = sdk.NET_DVR_SendWithRecvRemoteConfig(
            handle,
            byref(record),
            sizeof(record),
            byref(status),
            sizeof(status),
            byref(out_len)
        )

        status_text = c_byte_array_to_text(status.byErrorMsg)
        attempt = {
            "sdk_status": result,
            "out_len": out_len.value,
            "card_no": c_byte_array_to_text(status.byCardNo),
            "reader_no": status.dwReaderNo,
            "recv_status": status.byRecvStatus,
            "error_msg": status_text,
            "face_len": len(image_bytes),
            "prepared_image": os.path.basename(prepared_image_path),
        }
        attempts.append(attempt)

        if result == NET_SDK_CONFIG_STATUS_SUCCESS:
            ok = status.byRecvStatus == 1
            return {
                "status_code": 200 if ok else 400,
                "protocol": "sdk",
                "ok": ok,
                "message": "Face uploaded with SDK" if ok else "Device rejected SDK face record",
                "card_no": card_no,
                "prepared_image": os.path.basename(prepared_image_path),
                "face_len": len(image_bytes),
                "attempts": attempts,
                "device_status": attempt,
                "error": None if ok else (status_text or f"Device recv_status={status.byRecvStatus}"),
            }

        if result == NET_SDK_CONFIG_STATUS_NEEDWAIT:
            if time.time() - started_at > timeout_seconds:
                return {
                    "status_code": 0,
                    "protocol": "sdk",
                    "ok": False,
                    "error": f"SDK face upload timed out after {timeout_seconds} seconds",
                    "card_no": card_no,
                    "prepared_image": os.path.basename(prepared_image_path),
                    "face_len": len(image_bytes),
                    "attempts": attempts,
                }
            time.sleep(0.2)
            continue

        if result in (NET_SDK_CONFIG_STATUS_FINISH, NET_SDK_CONFIG_STATUS_FAILED, NET_SDK_CONFIG_STATUS_EXCEPTION):
            return {
                "status_code": 0,
                "protocol": "sdk",
                "ok": False,
                "error": status_text or f"SDK face upload ended with status {result}",
                "card_no": card_no,
                "prepared_image": os.path.basename(prepared_image_path),
                "face_len": len(image_bytes),
                "attempts": attempts,
                "device_status": attempt,
            }

        if result < 0:
            err = sdk.NET_DVR_GetLastError()
            return {
                "status_code": 0,
                "protocol": "sdk",
                "ok": False,
                "error": f"NET_DVR_SendWithRecvRemoteConfig failed. SDK Error: {err}",
                "sdk_error": err,
                "card_no": card_no,
                "prepared_image": os.path.basename(prepared_image_path),
                "face_len": len(image_bytes),
                "attempts": attempts,
            }

        return {
            "status_code": 0,
            "protocol": "sdk",
            "ok": False,
            "error": f"Unexpected SDK face upload status {result}",
            "card_no": card_no,
            "prepared_image": os.path.basename(prepared_image_path),
            "face_len": len(image_bytes),
            "attempts": attempts,
            "device_status": attempt,
        }


def upload_face_to_device_sdk(user_id: int, card_no: str, image_path: str, timeout_seconds: int = 45):
    card_bytes = card_no.encode("utf-8")
    profiles = [
        {"max_side": 640, "quality": 82},
        {"max_side": 480, "quality": 80},
        {"max_side": 320, "quality": 76},
        {"max_side": 1024, "quality": 88},
    ]
    reader_numbers = [1, 0]
    all_attempts = []
    last_result = None

    for profile in profiles:
        prepared_image_path = prepare_face_image_variant(
            image_path,
            max_side=profile["max_side"],
            quality=profile["quality"]
        )

        with open(prepared_image_path, "rb") as img_file:
            image_bytes = img_file.read()

        if not image_bytes:
            last_result = {
                "status_code": 0,
                "protocol": "sdk",
                "ok": False,
                "error": "Prepared face image is empty",
                "prepared_image": os.path.basename(prepared_image_path),
                "profile": profile,
            }
            all_attempts.append(last_result)
            continue

        for reader_no in reader_numbers:
            cond = NET_DVR_FACE_COND()
            cond.dwSize = sizeof(NET_DVR_FACE_COND)
            set_c_byte_array(cond.byCardNo, card_bytes)
            cond.dwFaceNum = 1
            cond.dwEnableReaderNo = reader_no

            handle = sdk.NET_DVR_StartRemoteConfig(
                user_id,
                NET_DVR_SET_FACE,
                byref(cond),
                sizeof(cond),
                None,
                None
            )
            if handle < 0:
                err = sdk.NET_DVR_GetLastError()
                last_result = {
                    "status_code": 0,
                    "protocol": "sdk",
                    "ok": False,
                    "error": f"NET_DVR_StartRemoteConfig(NET_DVR_SET_FACE) failed. SDK Error: {err}",
                    "sdk_error": err,
                    "prepared_image": os.path.basename(prepared_image_path),
                    "face_len": len(image_bytes),
                    "profile": profile,
                    "reader_no": reader_no,
                }
                all_attempts.append(last_result)
                continue

            try:
                result = send_face_record_to_device_sdk(
                    handle=handle,
                    card_no=card_no,
                    card_bytes=card_bytes,
                    image_bytes=image_bytes,
                    prepared_image_path=prepared_image_path,
                    timeout_seconds=timeout_seconds
                )
            finally:
                sdk.NET_DVR_StopRemoteConfig(handle)

            result["profile"] = profile
            result["reader_no"] = reader_no
            all_attempts.append(result)
            last_result = result

            if result.get("ok"):
                result["variant_attempts"] = [dict(attempt) for attempt in all_attempts]
                return result

    if last_result:
        last_result = dict(last_result)
        last_result["variant_attempts"] = [dict(attempt) for attempt in all_attempts]
        return last_result

    return {
        "status_code": 0,
        "protocol": "sdk",
        "ok": False,
        "error": "No SDK face upload attempts were made",
        "card_no": card_no,
        "variant_attempts": all_attempts,
    }


def upload_face_to_device(
    ip: str,
    username: str,
    password: str,
    person_id: str,
    image_path: str,
    sdk_port: int | None = None,
    isapi_port: int | None = None,
    isapi_https: bool | None = None,
    retries: int = 2
):
    """
    Tries common Hikvision ISAPI face enrollment combinations.
    SDK login usually uses port 8000, while ISAPI commonly listens on HTTP port 80.
    """
    candidate_endpoints = []

    def add_endpoint(scheme: str, port: int | None):
        if not port:
            return
        endpoint = (scheme, port)
        if endpoint not in candidate_endpoints:
            candidate_endpoints.append(endpoint)

    if isapi_port:
        add_endpoint("https" if isapi_https else "http", isapi_port)

    add_endpoint("https", 443)
    add_endpoint("http", 80)
    add_endpoint("https", 8443)
    add_endpoint("http", 8080)
    add_endpoint("http", sdk_port)

    prepared_image_path = prepare_face_image_for_device(image_path)
    face_record_json = f"""{{
    "FaceDataRecord": {{
        "faceLibType": "whiteFD",
        "FDID": "1",
        "FPID": "{person_id}"
    }}
}}"""

    auth_methods = [
        ("digest", HTTPDigestAuth(username, password)),
        ("basic", HTTPBasicAuth(username, password)),
    ]

    attempts = []
    last_error = None

    session = requests.Session()
    session.trust_env = False

    for scheme, port in candidate_endpoints:
        url = f"{scheme}://{ip}:{port}/ISAPI/Intelligent/FDLib/FaceDataRecord?format=json"

        for auth_name, auth in auth_methods:
            for attempt in range(1, retries + 1):
                try:
                    with open(prepared_image_path, "rb") as img_file:
                        files = {
                            "FaceDataRecord": (
                                None,
                                face_record_json,
                                "application/json"
                            ),
                            "img": (
                                os.path.basename(prepared_image_path),
                                img_file,
                                "image/jpeg"
                            )
                        }

                        response = session.post(
                            url,
                            auth=auth,
                            files=files,
                            verify=False,
                            timeout=30
                        )

                    result = {
                        "status_code": response.status_code,
                        "response_text": response.text,
                        "url": url,
                        "scheme": scheme,
                        "port": port,
                        "auth": auth_name,
                        "attempt": attempt,
                    }
                    attempts.append(result)

                    if response.status_code in (200, 201):
                        result["attempts"] = attempts
                        result["prepared_image"] = os.path.basename(prepared_image_path)
                        return result

                    if response.status_code not in (401, 403, 404, 405):
                        break

                except requests.exceptions.Timeout as e:
                    last_error = f"Timeout on {url} with {auth_name} auth (attempt {attempt}/{retries}): {str(e)}"
                    attempts.append({
                        "status_code": 0,
                        "url": url,
                        "scheme": scheme,
                        "port": port,
                        "auth": auth_name,
                        "attempt": attempt,
                        "error": last_error,
                    })
                except requests.exceptions.ConnectionError as e:
                    last_error = f"Connection error on {url} with {auth_name} auth (attempt {attempt}/{retries}): {str(e)}"
                    attempts.append({
                        "status_code": 0,
                        "url": url,
                        "scheme": scheme,
                        "port": port,
                        "auth": auth_name,
                        "attempt": attempt,
                        "error": last_error,
                    })
                    break
                except requests.exceptions.RequestException as e:
                    last_error = f"Request error on {url} with {auth_name} auth (attempt {attempt}/{retries}): {str(e)}"
                    attempts.append({
                        "status_code": 0,
                        "url": url,
                        "scheme": scheme,
                        "port": port,
                        "auth": auth_name,
                        "attempt": attempt,
                        "error": last_error,
                    })
                    break

                if attempt < retries:
                    time.sleep(1)

    if attempts:
        last_attempt = attempts[-1]
        has_device_response = any(item.get("status_code", 0) > 0 for item in attempts)
        return {
            "status_code": last_attempt.get("status_code", 0),
            "response_text": last_attempt.get("response_text", ""),
            "error": None if has_device_response else last_error,
            "attempts": attempts,
            "prepared_image": os.path.basename(prepared_image_path),
        }

    return {
        "status_code": 0,
        "response_text": "",
        "error": last_error,
        "attempts": attempts,
        "prepared_image": os.path.basename(prepared_image_path),
    }


def enroll_person_on_device(person_id: str, image_path: str, name: str | None = None):
    if not hik.connected or hik.user_id < 0:
        return {
            "ok": False,
            "message": "Saved locally. Device is not connected.",
            "card_result": None,
            "device_result": None,
        }

    with hik.lock:
        card_result = ensure_card_on_device_sdk(
            user_id=hik.user_id,
            card_no=person_id,
            name=name or person_id
        )

        if not card_result.get("ok"):
            return {
                "ok": False,
                "message": "Card/person setup failed before face upload",
                "card_result": card_result,
                "device_result": None,
            }

        device_result = upload_face_to_device_sdk(
            user_id=hik.user_id,
            card_no=person_id,
            image_path=image_path
        )

    return {
        "ok": bool(device_result.get("ok")),
        "message": "Face enrolled on device" if device_result.get("ok") else "Person saved, but device rejected face photo",
        "card_result": card_result,
        "device_result": device_result,
    }


# =========================================================
# STARTUP / SHUTDOWN
# =========================================================
@app.on_event("startup")
def on_startup():
    # Keep the HTTP bridge responsive even if the native SDK is slow to initialize.
    # SDK initialization is performed on /connect where errors can be returned as JSON.
    init_db()


@app.on_event("shutdown")
def on_shutdown():
    hik.cleanup()


# =========================================================
# UI
# =========================================================
@app.get("/", response_class=HTMLResponse)
def home():
    return """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Hikvision Bridge</title>
    <style>
        * { box-sizing: border-box; }
        body {
            margin: 0;
            font-family: Inter, Arial, sans-serif;
            background: #f5f7fb;
            color: #172033;
            min-height: 100vh;
            padding: 20px;
        }
        .container {
            max-width: 1180px;
            margin: 0 auto;
        }
        h1 {
            margin: 0 0 16px;
            font-size: 30px;
        }
        h2 {
            margin: 0 0 12px;
            font-size: 18px;
        }
        .grid {
            display: grid;
            grid-template-columns: 360px 1fr;
            gap: 16px;
            align-items: start;
        }
        .stack {
            display: grid;
            gap: 16px;
        }
        .card {
            background: #fff;
            border: 1px solid #d8e0ee;
            border-radius: 8px;
            padding: 16px;
            box-shadow: 0 8px 20px rgba(20, 31, 52, .06);
        }
        label {
            display: block;
            margin-top: 10px;
            margin-bottom: 5px;
            font-size: 13px;
            color: #5b677a;
        }
        input, button {
            width: 100%;
            border-radius: 6px;
            padding: 10px 11px;
            font-size: 14px;
        }
        input {
            border: 1px solid #cfd8e8;
            background: #fff;
            color: #172033;
        }
        button {
            border: none;
            cursor: pointer;
            margin-top: 10px;
            font-weight: 700;
        }
        .btn-green { background: #0f9f6e; color: white; }
        .btn-red { background: #d33f49; color: white; }
        .btn-blue { background: #2f6fed; color: white; }
        .btn-purple { background: #6554c0; color: white; }
        .muted-button { background: #e8edf6; color: #25324a; }
        .status-line {
            margin-top: 10px;
            padding: 10px;
            border-radius: 6px;
            background: #f0f4fa;
            color: #40506a;
            font-size: 13px;
        }
        pre {
            background: #101828;
            color: #dbeafe;
            border-radius: 6px;
            padding: 12px;
            max-height: 260px;
            overflow: auto;
            white-space: pre-wrap;
            word-break: break-word;
            font-size: 12px;
        }
        .upload-box {
            border: 1px dashed #9aa8bd;
            border-radius: 8px;
            padding: 12px;
            text-align: center;
            background: #f8fafc;
        }
        .small {
            font-size: 12px;
            color: #69758a;
            margin-top: 6px;
        }
        .preview {
            margin-top: 12px;
            width: 100%;
            max-height: 220px;
            object-fit: cover;
            border-radius: 6px;
            display: none;
        }
        .toolbar {
            display: flex;
            gap: 10px;
            align-items: center;
            margin-bottom: 12px;
        }
        .toolbar button {
            width: auto;
            min-width: 140px;
            margin-top: 0;
        }
        .people-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
            gap: 12px;
        }
        .event-list {
            display: grid;
            gap: 8px;
        }
        .person, .event {
            background: #f8fafc;
            border: 1px solid #d8e0ee;
            border-radius: 8px;
            padding: 10px;
        }
        .person img {
            width: 100%;
            aspect-ratio: 4 / 3;
            object-fit: cover;
            border-radius: 6px;
            background: #e8edf6;
        }
        .person-title, .event-title {
            margin-top: 8px;
            font-weight: 800;
        }
        .badge {
            display: inline-block;
            margin-top: 8px;
            padding: 4px 8px;
            border-radius: 999px;
            font-size: 12px;
            background: #e8edf6;
            color: #40506a;
        }
        .badge-ok { background: #dff7eb; color: #08734f; }
        .badge-bad { background: #ffe5e8; color: #a8202a; }
        @media (max-width: 900px) {
            .grid {
                grid-template-columns: 1fr;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>Turnstile Face Bridge</h1>

        <div class="grid">
            <div class="stack">
                <div class="card">
                    <h2>Device</h2>

                    <label>IP</label>
                    <input id="ip" value="10.10.19.2" placeholder="Device IP">

                    <label>SDK Port</label>
                    <input id="port" value="8000" type="number" placeholder="SDK Port">

                    <label>Username</label>
                    <input id="username" value="admin" placeholder="Username">

                    <label>Password</label>
                    <input id="password" type="password" placeholder="Password">

                    <button class="btn-green" onclick="connectDevice()">Connect</button>
                    <button class="btn-red" onclick="disconnectDevice()">Disconnect</button>
                    <button class="muted-button" onclick="resetSdk()">Reset Local SDK</button>
                    <div id="deviceStatus" class="status-line">Not connected</div>
                </div>

                <div class="card">
                    <h2>Add Person</h2>

                    <label>Person/Card ID</label>
                    <input id="personId" placeholder="Example: 1234">

                    <label>Name</label>
                    <input id="personName" placeholder="Person name">

                    <div class="upload-box">
                        <input id="faceFile" type="file" accept="image/*" onchange="previewImage(event)">
                        <img id="preview" class="preview" alt="preview">
                    </div>

                    <button class="btn-purple" onclick="addPerson()">Save Person + Enroll</button>
                    <button class="muted-button" onclick="uploadFaceTest()">Test Photo Only</button>
                </div>
            </div>

            <div class="stack">
                <div class="card">
                    <h2>People</h2>
                    <div class="toolbar">
                        <button class="btn-blue" onclick="loadPeople()">Refresh</button>
                        <button class="btn-green" onclick="simulateSelectedVerify()">Simulate Verify</button>
                    </div>
                    <div id="peopleList" class="people-list"></div>
                </div>

                <div class="card">
                    <h2>Verification Events</h2>
                    <div id="eventList" class="event-list"></div>
                </div>

                <div class="card">
                    <h2>Last Response</h2>
                    <pre id="result">Ready...</pre>
                </div>
            </div>
        </div>
    </div>

    <script>
        function show(data) {
            document.getElementById("result").textContent =
                typeof data === "string" ? data : JSON.stringify(data, null, 2);
        }

        function setDeviceStatus(data) {
            const el = document.getElementById("deviceStatus");
            if (data.connected) {
                el.textContent = `Connected to ${data.ip}:${data.port} as ${data.username || ""}`;
            } else {
                el.textContent = "Not connected";
            }
        }

        function selectedPersonId() {
            return document.getElementById("personId").value.trim();
        }

        function previewImage(event) {
            const file = event.target.files[0];
            const preview = document.getElementById("preview");
            if (!file) {
                preview.style.display = "none";
                preview.src = "";
                return;
            }
            preview.src = URL.createObjectURL(file);
            preview.style.display = "block";
        }

        async function connectDevice() {
            try {
                const payload = {
                    ip: document.getElementById("ip").value.trim(),
                    port: Number(document.getElementById("port").value),
                    username: document.getElementById("username").value.trim(),
                    password: document.getElementById("password").value
                };
                if (!payload.password) {
                    show({ ok: false, message: "Enter the device password before connecting." });
                    return;
                }
                const res = await fetch("/connect", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload)
                });
                const data = await res.json();
                show(data);
                if (data.ok) setDeviceStatus({ connected: true, ...data });
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function disconnectDevice() {
            try {
                const res = await fetch("/disconnect", { method: "POST" });
                const data = await res.json();
                show(data);
                setDeviceStatus({ connected: false });
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function resetSdk() {
            try {
                const res = await fetch("/sdk-reset", { method: "POST" });
                const data = await res.json();
                show(data);
                setDeviceStatus({ connected: false });
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function uploadFaceTest() {
            try {
                const input = document.getElementById("faceFile");
                if (!input.files.length) {
                    show({ ok: false, message: "Please choose an image first" });
                    return;
                }
                const formData = new FormData();
                formData.append("file", input.files[0]);
                const res = await fetch("/face/test-upload", { method: "POST", body: formData });
                show(await res.json());
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function addPerson() {
            try {
                const fileInput = document.getElementById("faceFile");
                if (!fileInput.files.length) {
                    show({ ok: false, message: "Please choose an image first" });
                    return;
                }
                const formData = new FormData();
                formData.append("file", fileInput.files[0]);
                const personId = document.getElementById("personId").value.trim();
                const personName = document.getElementById("personName").value.trim();
                if (personId) formData.append("person_id", personId);
                if (personName) formData.append("name", personName);
                formData.append("enroll_device", "true");
                const res = await fetch("/people", { method: "POST", body: formData });
                const data = await res.json();
                show(data);
                await loadPeople();
                await loadEvents();
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function loadPeople() {
            const res = await fetch("/people");
            const data = await res.json();
            const list = document.getElementById("peopleList");
            list.innerHTML = "";
            if (!data.people.length) {
                list.innerHTML = "<div class='small'>No people saved yet.</div>";
                return;
            }
            for (const person of data.people) {
                const ok = person.enrollment && person.enrollment.ok;
                const div = document.createElement("div");
                div.className = "person";
                div.innerHTML = `
                    <img src="${person.photo_url}" alt="">
                    <div class="person-title">${person.name}</div>
                    <div class="small">ID: ${person.person_id}</div>
                    <span class="badge ${ok ? "badge-ok" : "badge-bad"}">${ok ? "Device enrolled" : "Saved locally"}</span>
                    <button class="btn-green" onclick="simulateVerify('${person.person_id}')">Simulate Verify</button>
                `;
                list.appendChild(div);
            }
        }

        async function loadEvents() {
            const res = await fetch("/events");
            const data = await res.json();
            const list = document.getElementById("eventList");
            list.innerHTML = "";
            if (!data.events.length) {
                list.innerHTML = "<div class='small'>No verification events yet.</div>";
                return;
            }
            for (const event of data.events) {
                const div = document.createElement("div");
                div.className = "event";
                div.innerHTML = `
                    <div class="event-title">${event.name || event.person_id}</div>
                    <div class="small">ID: ${event.person_id}</div>
                    <div class="small">Result: ${event.result}</div>
                    <div class="small">Time: ${event.received_at}</div>
                `;
                list.appendChild(div);
            }
        }

        async function simulateVerify(personId) {
            const res = await fetch("/simulate-verify", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ person_id: personId })
            });
            const data = await res.json();
            show(data);
            await loadEvents();
        }

        async function simulateSelectedVerify() {
            const personId = selectedPersonId();
            if (!personId) {
                show({ ok: false, message: "Enter a Person/Card ID first" });
                return;
            }
            await simulateVerify(personId);
        }

        async function boot() {
            try {
                const status = await (await fetch("/status")).json();
                setDeviceStatus(status);
            } catch (_) {}
            await loadPeople();
            await loadEvents();
        }
        boot();
    </script>
</body>
</html>
"""
OLD_HOME_UNUSED = """
            color: #fff;
            min-height: 100vh;
            padding: 24px;
        }
        .container {
            max-width: 1100px;
            margin: 0 auto;
        }
        h1 {
            margin-top: 0;
            text-align: center;
        }
        .grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 20px;
        }
        .card {
            background: #1e293b;
            border-radius: 16px;
            padding: 20px;
            box-shadow: 0 10px 25px rgba(0,0,0,.25);
        }
        .full {
            grid-column: 1 / -1;
        }
        label {
            display: block;
            margin-top: 12px;
            margin-bottom: 6px;
            font-size: 14px;
            color: #cbd5e1;
        }
        input, button {
            width: 100%;
            border: none;
            border-radius: 10px;
            padding: 12px;
            font-size: 14px;
        }
        input {
            background: #334155;
            color: #fff;
        }
        button {
            cursor: pointer;
            margin-top: 12px;
            font-weight: bold;
        }
        .btn-green { background: #22c55e; color: white; }
        .btn-red { background: #ef4444; color: white; }
        .btn-blue { background: #3b82f6; color: white; }
        .btn-purple { background: #8b5cf6; color: white; }
        pre {
            background: #020617;
            color: #93c5fd;
            border-radius: 10px;
            padding: 14px;
            min-height: 220px;
            overflow: auto;
            white-space: pre-wrap;
            word-break: break-word;
        }
        .upload-box {
            border: 2px dashed #475569;
            border-radius: 12px;
            padding: 16px;
            text-align: center;
            background: #0f172a;
        }
        .small {
            font-size: 13px;
            color: #94a3b8;
            margin-top: 8px;

        }
        .preview {
            margin-top: 15px;
            max-width: 220px;
            max-height: 220px;
            border-radius: 10px;
            display: none;
        }
        .toolbar {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 10px;
        }
        .people-list, .event-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
            gap: 12px;
        }
        .person, .event {
            background: #0f172a;
            border: 1px solid #334155;
            border-radius: 8px;
            padding: 12px;
        }
        .person img {
            width: 100%;
            aspect-ratio: 4 / 3;
            object-fit: cover;
            border-radius: 6px;
            background: #020617;
        }
        .person-title, .event-title {
            margin-top: 10px;
            font-weight: bold;
        }
        .badge {
            display: inline-block;
            margin-top: 8px;
            padding: 4px 8px;
            border-radius: 999px;
            font-size: 12px;
            background: #334155;
            color: #cbd5e1;
        }
        .badge-ok { background: #166534; color: #dcfce7; }
        .badge-bad { background: #7f1d1d; color: #fee2e2; }
        @media (max-width: 800px) {
            .grid {
                grid-template-columns: 1fr;
            }
            .full {
                grid-column: auto;
            }
            .toolbar {
                grid-template-columns: 1fr;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>Hikvision Bridge Test Panel</h1>

        <div class="grid">
            <div class="card">
                <h2>Device Connect</h2>

                <label>IP</label>
                <input id="ip" value="10.10.19.2" placeholder="Device IP">

                <label>Port</label>
                <input id="port" value="8000" type="number" placeholder="Port">

                <label>ISAPI Web Port</label>
                <input id="isapiPort" type="number" placeholder="Auto or camera web port">

                <label>ISAPI Uses HTTPS</label>
                <input id="isapiHttps" type="checkbox">

                <label>Username</label>
                <input id="username" value="admin" placeholder="Username">

                <label>Password</label>
                <input id="password" type="password" placeholder="Password">

                <button class="btn-green" onclick="connectDevice()">Connect</button>
                <button class="btn-red" onclick="disconnectDevice()">Disconnect</button>
                <button class="btn-blue" onclick="getStatus()">Status</button>
            </div>

            <div class="card">
                <h2>Add Person</h2>

                <label>Person ID</label>
                <input id="personId" placeholder="Leave empty for auto ID">

                <label>Name</label>
                <input id="personName" placeholder="Person name">

                <div class="upload-box">
                    <input id="faceFile" type="file" accept="image/*" onchange="previewImage(event)">
                    <div class="small">Choose a face photo. The bridge saves it locally and tries device enrollment.</div>
                    <img id="preview" class="preview" alt="preview">
                </div>

                <button class="btn-purple" onclick="addPerson()">Save Person + Enroll</button>
                <button class="btn-blue" onclick="uploadFaceTest()">Test Photo Only</button>
            </div>

            <div class="card full">
                <h2>People</h2>
                <div class="toolbar">
                    <button class="btn-blue" onclick="loadPeople()">Refresh People</button>
                    <button class="btn-green" onclick="simulateSelectedVerify()">Simulate Selected Verify</button>
                </div>
                <div id="peopleList" class="people-list"></div>
            </div>

            <div class="card full">
                <h2>Verification Events</h2>
                <button class="btn-blue" onclick="loadEvents()">Refresh Events</button>
                <div id="eventList" class="event-list"></div>
            </div>

            <div class="card full">
                <h2>Response</h2>
                <pre id="result">Ready...</pre>
            </div>
        </div>
    </div>

    <script>
        function show(data) {
            document.getElementById("result").textContent =
                typeof data === "string" ? data : JSON.stringify(data, null, 2);
        }

        function selectedPersonId() {
            return document.getElementById("personId").value.trim();
        }

        function previewImage(event) {
            const file = event.target.files[0];
            const preview = document.getElementById("preview");

            if (!file) {
                preview.style.display = "none";
                preview.src = "";
                return;
            }

            preview.src = URL.createObjectURL(file);
            preview.style.display = "block";
        }

        async function connectDevice() {
            try {
                const payload = {
                    ip: document.getElementById("ip").value.trim(),
                    port: Number(document.getElementById("port").value),
                    username: document.getElementById("username").value.trim(),
                    password: document.getElementById("password").value
                };

                const isapiPort = document.getElementById("isapiPort").value.trim();
                if (isapiPort) {
                    payload.isapi_port = Number(isapiPort);
                    payload.isapi_https = document.getElementById("isapiHttps").checked;
                }

                const res = await fetch("/connect", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload)
                });

                const data = await res.json();
                show(data);
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function disconnectDevice() {
            try {
                const res = await fetch("/disconnect", {
                    method: "POST"
                });

                const data = await res.json();
                show(data);
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }


        async function getStatus() {
            try {
                const res = await fetch("/status");
                const data = await res.json();
                show(data);
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function uploadFaceTest() {
            try {
                const input = document.getElementById("faceFile");
                if (!input.files.length) {
                    show({ ok: false, message: "Please choose an image first" });
                    return;
                }

                const formData = new FormData();
                formData.append("file", input.files[0]);

                const res = await fetch("/face/test-upload", {
                    method: "POST",
                    body: formData
                });

                const data = await res.json();
                show(data);
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function addPerson() {
            try {
                const fileInput = document.getElementById("faceFile");
                if (!fileInput.files.length) {
                    show({ ok: false, message: "Please choose an image first" });
                    return;
                }

                const formData = new FormData();
                formData.append("file", fileInput.files[0]);

                const personId = document.getElementById("personId").value.trim();
                if (personId) {
                    formData.append("person_id", personId);
                }
                const personName = document.getElementById("personName").value.trim();
                if (personName) {
                    formData.append("name", personName);
                }
                formData.append("enroll_device", "true");

                const res = await fetch("/people", {
                    method: "POST",
                    body: formData
                });

                const data = await res.json();
                show(data);
                await loadPeople();
                await loadEvents();
            } catch (err) {
                show({ ok: false, error: String(err) });
            }
        }

        async function loadPeople() {
            const res = await fetch("/people");
            const data = await res.json();
            const list = document.getElementById("peopleList");
            list.innerHTML = "";

            if (!data.people.length) {
                list.innerHTML = "<div class='small'>No people saved yet.</div>";
                return;
            }

            for (const person of data.people) {
                const ok = person.enrollment && person.enrollment.ok;
                const div = document.createElement("div");
                div.className = "person";
                div.innerHTML = `
                    <img src="${person.photo_url}" alt="">
                    <div class="person-title">${person.name}</div>
                    <div class="small">ID: ${person.person_id}</div>
                    <span class="badge ${ok ? "badge-ok" : "badge-bad"}">${ok ? "Device enrolled" : "Local / device failed"}</span>
                    <button class="btn-green" onclick="simulateVerify('${person.person_id}')">Simulate Verify</button>
                `;
                list.appendChild(div);
            }
        }

        async function loadEvents() {
            const res = await fetch("/events");
            const data = await res.json();
            const list = document.getElementById("eventList");
            list.innerHTML = "";

            if (!data.events.length) {
                list.innerHTML = "<div class='small'>No verification events yet.</div>";
                return;
            }

            for (const event of data.events) {
                const div = document.createElement("div");
                div.className = "event";
                div.innerHTML = `
                    <div class="event-title">${event.name || event.person_id}</div>
                    <div class="small">ID: ${event.person_id}</div>
                    <div class="small">Result: ${event.result}</div>
                    <div class="small">Time: ${event.received_at}</div>
                `;
                list.appendChild(div);
            }
        }

        async function simulateVerify(personId) {
            const res = await fetch("/simulate-verify", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ person_id: personId })
            });
            const data = await res.json();
            show(data);
            await loadEvents();
        }

        async function simulateSelectedVerify() {
            const personId = selectedPersonId();
            if (!personId) {
                show({ ok: false, message: "Enter/select a Person ID first" });
                return;
            }
            await simulateVerify(personId);
        }

        loadPeople();
        loadEvents();
    </script>
</body>
</html>
    """


# =========================================================
# API
# =========================================================
@app.get("/uploads/{file_name}")
def get_uploaded_file(file_name: str):
    safe_name = os.path.basename(file_name)
    path = os.path.join(UPLOAD_DIR, safe_name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path)


@app.get("/people")
def list_people():
    with people_lock:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT person_id, name, photo_path, photo_url, validation, enrollment,
                           created_at, updated_at
                    FROM people
                    ORDER BY updated_at DESC, created_at DESC
                    """
                )
                people = [row_to_dict(row) for row in cur.fetchall()]
                return {
                    "ok": True,
                    "count": len(people),
                    "people": people,
                }


@app.post("/people")
async def add_person(
    file: UploadFile = File(...),
    person_id: str | None = Form(default=None),
    name: str | None = Form(default=None),
    enroll_device: bool = Form(default=True)
):
    try:
        if not file.content_type or not file.content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="File must be an image")

        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Empty file")

        save_path = save_uploaded_image(file.filename or "image.jpg", content)
        validation = validate_image_file(save_path, file.filename, file.content_type, content)
        if not validation["ok"]:
            raise HTTPException(status_code=400, detail="Image failed validation")

        final_person_id = person_id or str(uuid.uuid4())[:8]
        final_name = name or final_person_id

        enrollment = None
        if enroll_device:
            enrollment = enroll_person_on_device(final_person_id, save_path, final_name)

        person = upsert_person_record(
            person_id=final_person_id,
            name=final_name,
            image_path=save_path,
            validation=validation,
            enrollment=enrollment
        )
        backend_person = forward_person_to_backend(person, enrollment)

        return {
            "ok": True,
            "message": "Person saved, synced to backend, and enrolled on device." if backend_person.get("ok") and enrollment and enrollment.get("ok") else "Person saved; backend sync or device enrollment needs attention.",
            "person": person,
            "enrollment": enrollment,
            "backend": backend_person,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/events")
def list_events():
    with people_lock:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT event_id, person_id, name, photo_url, result, method, device_ip, received_at
                    FROM verification_events
                    ORDER BY received_at DESC
                    LIMIT 100
                    """
                )
                events = [row_to_dict(row) for row in cur.fetchall()]
                return {
                    "ok": True,
                    "count": len(events),
                    "events": events,
                }


@app.post("/device/verify")
def device_verify(payload: VerifyRequest):
    event = add_verification_event(
        person_id=payload.person_id,
        result=payload.result,
        method=payload.method,
        device_ip=payload.device_ip,
        person_name=payload.person_name,
        event_id=payload.event_id,
        event_type=payload.event_type,
        direction=payload.direction,
        access_point_id=payload.access_point_id,
        hikcentral_point_id=payload.hikcentral_point_id,
        card_no=payload.card_no,
        message=payload.message,
        raw=payload.dict(),
    )
    return {
        "ok": True,
        "message": "Verification event saved and forwarded to backend" if event.get("backend", {}).get("ok") else "Verification event saved locally; backend forwarding needs attention",
        "event": event,
    }


@app.post("/simulate-verify")
def simulate_verify(payload: VerifyRequest):
    event = add_verification_event(
        person_id=payload.person_id,
        result=payload.result,
        method="simulated",
        device_ip=payload.device_ip,
        person_name=payload.person_name,
        event_id=payload.event_id,
        event_type=payload.event_type,
        direction=payload.direction,
        access_point_id=payload.access_point_id,
        hikcentral_point_id=payload.hikcentral_point_id,
        card_no=payload.card_no,
        message=payload.message,
        raw=payload.dict(),
    )
    return {
        "ok": True,
        "message": "Simulated verification saved and forwarded to backend" if event.get("backend", {}).get("ok") else "Simulated verification saved locally; backend forwarding needs attention",
        "event": event,
    }


@app.get("/status")
def get_status():
    return hik.status()


@app.post("/connect")
def connect_device(payload: ConnectRequest):
    try:
        return hik.connect(
            ip=payload.ip,
            port=payload.port,
            username=payload.username,
            password=payload.password,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/disconnect")
def disconnect_device():
    try:
        return hik.disconnect()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/sdk-reset")
def reset_sdk():
    try:
        return hik.reset_sdk()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/face/test-upload")
async def face_test_upload(file: UploadFile = File(...)):
    try:
        if not file.content_type or not file.content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="File must be an image")

        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Empty file")

        save_path = save_uploaded_image(file.filename or "image.jpg", content)
        return validate_image_file(save_path, file.filename, file.content_type, content)

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/face/upload-to-device")
async def face_upload_to_device(
    file: UploadFile = File(...),
    person_id: str | None = Form(default=None)
):
    try:
        if not hik.connected or not hik.device_ip or not hik.username or not hik.password:
            raise HTTPException(status_code=400, detail="Device is not connected. Connect first.")

        if not file.content_type or not file.content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="File must be an image")

        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Empty file")


        save_path = save_uploaded_image(file.filename or "image.jpg", content)
        validation = validate_image_file(save_path, file.filename, file.content_type, content)

        if not validation["ok"]:
            return {
                "ok": False,
                "message": "Image failed validation, not sent to device",
                "validation": validation
            }

        final_person_id = person_id or str(uuid.uuid4())[:8]

        with hik.lock:
            card_result = ensure_card_on_device_sdk(
                user_id=hik.user_id,
                card_no=final_person_id,
                name=final_person_id
            )

            if not card_result.get("ok"):
                return {
                    "ok": False,
                    "error": card_result.get("error", "Failed to create card/person record"),
                    "message": "SDK card/person setup failed before face upload",
                    "person_id": final_person_id,
                    "device_ip": hik.device_ip,
                    "validation": validation,
                    "card_result": card_result
                }

            device_result = upload_face_to_device_sdk(
                user_id=hik.user_id,
                card_no=final_person_id,
                image_path=save_path
            )

        status_code = device_result["status_code"]
        success = device_result.get("ok", False) or status_code in (200, 201)

        # Check if upload failed completely
        if device_result.get("error"):
            return {
                "ok": False,
                "error": device_result["error"],
                "message": "SDK face upload failed",
                "person_id": final_person_id,
                "device_ip": hik.device_ip,
                "validation": validation,
                "card_result": card_result,
                "device_result": device_result
            }

        status_code = device_result["status_code"]
        success = device_result.get("ok", False) or status_code in (200, 201)

        return {
            "ok": success,
            "message": "Face uploaded to device" if success else "Device did not accept the SDK face upload",
            "person_id": final_person_id,
            "device_ip": hik.device_ip,
            "validation": validation,
            "card_result": card_result,
            "device_result": device_result
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":
    uvicorn.run("app:app", host="127.0.0.1", port=5001, reload=False)
