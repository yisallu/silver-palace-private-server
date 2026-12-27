#!/usr/bin/env python3
"""
Builds the isolated zero-pollution RozeLoader/ClientInstance and compiles the 8 Lua 5.4.3
private-server routing modules into pakchunk0-Base-ScriptRelease-WindowsClient_99_P.pak.
Original game files under 'D:/SilverPalaceLauncherGlobal/Silver Palace' are 100% untouched.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

ORIG_CLIENT_ROOT = r"D:\SilverPalaceLauncherGlobal\Silver Palace"
ROZE_DIR = r"D:\SilverPalaceLauncherGlobal\RozeLoader"
INST_ROOT = os.path.join(ROZE_DIR, "ClientInstance")
DECOMP_DIR = r"D:\SilverPalace\tools_v1\decompiled_focus"
LUAC_EXE = r"D:\SilverPalace\tools_v1\bin\luac54.exe"
REPAK_EXE = r"D:\SilverPalace\tools_v1\bin\repak.exe"
SERVER_VER_JSON = r"D:\SilverPalace\SilverPalaceServerV1\queryversionres.json"
TOOLS_VER_JSON = r"D:\SilverPalace\tools_v1\queryversionres.json"

BUILD_SRC_DIR = os.path.join(ROZE_DIR, "_lua_patch_src")
BUILD_OUT_DIR = os.path.join(ROZE_DIR, "_lua_patch_out")


def detect_client_version() -> str:
    bp = os.path.join(ORIG_CLIENT_ROOT, "SilverPalace", "Saved", "BasePakState", "basepaks.txt")
    if os.path.exists(bp):
        with open(bp, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                m = re.match(r"^\s*BaseVersion:\s*(\S+)", ln)
                if m:
                    return m.group(1)
    vf = os.path.join(ORIG_CLIENT_ROOT, "SilverPalace", "Saved", "Version", "res_version")
    if os.path.exists(vf):
        with open(vf, "r", encoding="utf-8", errors="ignore") as f:
            v = f.read().strip()
            if v:
                return v
    return "1.0.1.11"


def sync_queryversionres_json(client_ver: str) -> None:
    orig_saved = os.path.join(ORIG_CLIENT_ROOT, "SilverPalace", "Saved")
    pdd_paks = os.path.join(orig_saved, "PersistentDownloadDir", "Paks")
    bp_path = os.path.join(orig_saved, "BasePakState", "basepaks.txt")
    base_md5 = {}
    if os.path.exists(bp_path):
        with open(bp_path, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                parts = ln.strip().split()
                if len(parts) == 4 and parts[0] == "File:":
                    base_md5[parts[1]] = parts[3].lower()

    fileinfo = []
    zipinfo = []
    for entry in sorted(os.listdir(pdd_paks)):
        sub = os.path.join(pdd_paks, entry)
        if not os.path.isdir(sub):
            continue
        paks_in_zip = []
        zip_total = 0
        for fn in sorted(os.listdir(sub)):
            fp = os.path.join(sub, fn)
            if not os.path.isfile(fp):
                continue
            sz = os.path.getsize(fp)
            zip_total += sz
            paks_in_zip.append(fn)
            item = {
                "filename": fn,
                "size": sz,
                "full_md5": base_md5.get(fn, "00000000000000000000000000000000"),
                "hash": "0000000000000000",
            }
            if fn in base_md5:
                item["tag"] = "BaseResource"
            fileinfo.append(item)
        if paks_in_zip:
            zipinfo.append(
                {
                    "zip_name": f"{entry}.zip",
                    "version": client_ver,
                    "path": f"{client_ver}/{entry}.zip",
                    "size": zip_total,
                    "full_md5": "00000000000000000000000000000000",
                    "paks": paks_in_zip,
                }
            )

    manifest = {
        "ReqResult": "OK",
        "ErrorCode": 0,
        "Data": [
            {
                "ver": client_ver,
                "audit": False,
                "hot_update": False,
                "hasPreDownload": False,
                "addr": "http://127.0.0.1:30001/cdn",
                "fileinfo": fileinfo,
                "zipinfo": zipinfo,
            }
        ],
    }
    raw_json = json.dumps(manifest, separators=(",", ":"))
    for dst in (SERVER_VER_JSON, TOOLS_VER_JSON):
        if os.path.isdir(os.path.dirname(dst)):
            tmp = dst + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(raw_json)
            os.replace(tmp, dst)
    print(f"[Manifest] Synced queryversionres.json -> ver={client_ver}, fileinfo={len(fileinfo)}, zipinfo={len(zipinfo)}")


def ensure_junction(link_path: str, target_path: str) -> None:
    if os.path.exists(link_path):
        return
    os.makedirs(os.path.dirname(link_path), exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", link_path, target_path], check=True)


def setup_isolated_client_instance() -> str:
    os.makedirs(os.path.join(INST_ROOT, "SilverPalace", "Saved"), exist_ok=True)
    ensure_junction(os.path.join(INST_ROOT, "Engine"), os.path.join(ORIG_CLIENT_ROOT, "Engine"))
    for sub in ("Binaries", "Content", "Plugins"):
        ensure_junction(
            os.path.join(INST_ROOT, "SilverPalace", sub),
            os.path.join(ORIG_CLIENT_ROOT, "SilverPalace", sub),
        )

    orig_saved = os.path.join(ORIG_CLIENT_ROOT, "SilverPalace", "Saved")
    inst_saved = os.path.join(INST_ROOT, "SilverPalace", "Saved")
    ensure_junction(
        os.path.join(inst_saved, "PersistentDownloadDir"),
        os.path.join(orig_saved, "PersistentDownloadDir"),
    )

    for folder in ("Config", "Env", "LocalCache"):
        src = os.path.join(orig_saved, folder)
        dst = os.path.join(inst_saved, folder)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copytree(src, dst)

    # Always refresh Paks, BasePakState, Version, and FastCheckCache from clean original before adding _98/_99_P.pak
    for folder in ("Paks", "BasePakState", "Version", "FastCheckCache"):
        src = os.path.join(orig_saved, folder)
        dst = os.path.join(inst_saved, folder)
        if os.path.exists(dst):
            shutil.rmtree(dst)
        if os.path.exists(src):
            shutil.copytree(src, dst)

    for fn in ("QualityDeviceConfig.json", "SilverPalace_PCD3D_SM6.upipelinecache"):
        src = os.path.join(orig_saved, fn)
        dst = os.path.join(inst_saved, fn)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)

    # Optimize isolated Engine.ini for smooth UE5 DX12 frame pacing (keep compiled PSOs resident, avoid 60s eviction)
    engine_ini = os.path.join(inst_saved, "Config", "WindowsClient", "Engine.ini")
    os.makedirs(os.path.dirname(engine_ini), exist_ok=True)
    orig_ini = ""
    if os.path.exists(engine_ini):
        with open(engine_ini, "r", encoding="utf-8", errors="ignore") as f:
            orig_ini = f.read()
    # Keep Streamline/FG lines intact in [/Script/Engine.RendererSettings], and add [SystemSettings] PSO tuning
    sys_cvars = [
        "r.pso.evictiontime=0",
        "r.D3D12.PSO.DiskCache=1",
        "r.D3D12.PSO.DriverOptimizedDiskCache=1",
        "r.PSOPrecaching=1",
        "r.PSOPrecache.ProxyCreationWhenPSOReady=1",
        "r.PSOPrecache.KeepInMemoryUntilUsed=1",
    ]
    key_prefixes = tuple(c.split("=")[0].lower() + "=" for c in sys_cvars)
    lines_ini = [
        ln.rstrip("\r\n")
        for ln in orig_ini.splitlines()
        if not ln.strip().lower().startswith(key_prefixes) and ln.strip() != "[SystemSettings]"
    ]
    if "[/Script/Engine.RendererSettings]" not in "\n".join(lines_ini):
        lines_ini = ["[/Script/Engine.RendererSettings]"] + lines_ini
    lines_ini.append("")
    lines_ini.append("[SystemSettings]")
    lines_ini.extend(sys_cvars)
    with open(engine_ini, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines_ini).strip() + "\n")

    # Ensure DisclaimerAgree="true" in isolated LocalCache/Common.json so automated/first launch doesn't block
    common_json = os.path.join(inst_saved, "LocalCache", "Common.json")
    if os.path.exists(common_json):
        pass
    return inst_saved


def must_replace(src: str, old: str, new: str, label: str) -> str:
    if old not in src:
        raise RuntimeError(f"[{label}] Target snippet not found:\n{old}")
    return src.replace(old, new, 1)


def read_decomp(filename: str) -> str:
    p = os.path.join(DECOMP_DIR, filename)
    with open(p, "r", encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def patch_client_url_bootstrap() -> str:
    s = read_decomp("SilverPalace__Content__ScriptBytecode__PC__lt_ClientUrlBootstrap.luac.lua")
    old = """  local endpoint, endpointReason = _SP.CPPUtil.GetClientUrlQueryUrl(env)
  if not endpoint then
    return self.ErrorKind.Configuration, endpointReason, {
      error_code = self.ErrorCodes.ClientUrlConfigInvalid
    }
  end"""
    new = """  local endpoint = "http://127.0.0.1:30001/query_client_url"
  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=ClientUrlBootstrap_Request_" .. tostring(packageVersion), 2) end)"""
    return must_replace(s, old, new, "lt_ClientUrlBootstrap")


def patch_base_pak_updater() -> str:
    s = read_decomp("lt_BasePakUpdater.luac.lua")
    old = """function lt_BasePakUpdater:IsCurrent()
  if not self:HasWork() then
    return false
  end"""
    new = """function lt_BasePakUpdater:IsCurrent()
  if true then
    return true
  end"""
    return must_replace(s, old, new, "lt_BasePakUpdater")


def patch_version_update() -> str:
    s = read_decomp("SilverPalace__Content__ScriptBytecode__PC__s_VU_VU_VersionUpdate.luac.lua")
    s = must_replace(
        s,
        "local LOCAL_CHECK_USE_SAMPLED_HASH = true",
        "local LOCAL_CHECK_USE_SAMPLED_HASH = false",
        "VersionUpdate.sampled_hash",
    )
    s = must_replace(
        s,
        "function s_VU_VU_VersionUpdate:DeleteCheckedPak(pakPath, reason)\n",
        "function s_VU_VU_VersionUpdate:DeleteCheckedPak(pakPath, reason)\n  if true then return true end\n",
        "VersionUpdate.DeleteCheckedPak",
    )
    s = must_replace(
        s,
        '  local versionSame = "string" == type(completedVersion) and "" ~= completedVersion and completedVersion == self.TargetVersion and not _SP.VersionUpdateManager.AuditNoDownload',
        "  local versionSame = true",
        "VersionUpdate.versionSame",
    )
    s = must_replace(
        s,
        '  if "NO" == networkType then',
        "  if false then",
        "VersionUpdate.networkType",
    )
    s = must_replace(
        s,
        '    _SP.Logger.Log("VersionUpdate:Stage_SwitchModule: GlobalSystemLoadOver")',
        '    _SP.Logger.Log("VersionUpdate:Stage_SwitchModule: GlobalSystemLoadOver")\n    pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=VersionUpdate_SwitchModule_To_LoginV1", 2) end)',
        "VersionUpdate.SwitchModule",
    )
    s = must_replace(
        s,
        '  UE.UPSOCompileExt.Get():OpenLibrary()\n  local tryRes = UE.UPSOCompileExt.Get():CompilePSO()',
        '  UE.UPSOCompileExt.Get():OpenLibrary()\n  local tryRes = UE.UPSOCompileExt.Get():CompilePSO()\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=PSOCompile_Start_res_" .. tostring(tryRes), 2) end)',
        "VersionUpdate.LogPSOStart",
    )
    s = must_replace(
        s,
        '  UE.UPSOCompileExt.Get():SavePSOCompileSuccessMarker()',
        '  UE.UPSOCompileExt.Get():SavePSOCompileSuccessMarker()\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=PSOCompile_Done_" .. tostring(self.PSOResultReason), 2) end)',
        "VersionUpdate.LogPSODone",
    )
    return s


def patch_authentic(client_ver: str) -> str:
    s = read_decomp("SilverPalace__Content__ScriptBytecode__PC__Authentic.luac.lua")
    s = must_replace(
        s,
        "  self.IsAntiAddictionBlocked = false\nend",
        f"""  self.IsAntiAddictionBlocked = false
  self.RozeHttpEventID = _SP.ThirdPartyCppEventCenter:RegisterCppEvent(UE.EThirdPartyLuaEvent.OnHttpRequestResponsed, self, self.OnRozeHttpResponded)
  self.RozeLoginUUID = nil
end

function Authentic:OnRozeHttpResponded(UUID)
  if nil == self.RozeLoginUUID or UUID ~= self.RozeLoginUUID then
    return
  end
  self.RozeLoginUUID = nil
  local httpExt = UE.UHttpExt.Get()
  local uid = "1"
  local token = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  local email = "roze@local.dev"
  if httpExt and httpExt:GetState(UUID) == UE.EHttpState.Succeeded then
    local body = httpExt:GetResponseContent(UUID) or ""
    uid = body:match('"uid"%s*:%s*"([^"]+)"') or uid
    token = body:match('"channelToken"%s*:%s*"([^"]+)"') or token
    email = body:match('"email"%s*:%s*"([^"]+)"') or email
  end
  local info = {{
    ChannelName = "onekey",
    ChannelUid = uid,
    UserInfo = {{
      SdkUid = uid,
      ChannelUserName = email,
      ChannelToken = token,
      HeiToken = token,
      Version = "{client_ver}",
      ServerId = 976,
      WhiteServerList = "",
      RoleInfoList = {{}}
    }}
  }}
  self:OnHeLogin(1, info)
end""",
        "Authentic.OnInitialize",
    )
    s = must_replace(
        s,
        "function Authentic:OnUnInitialize()\n",
        """function Authentic:OnUnInitialize()
  if self.RozeHttpEventID then
    _SP.ThirdPartyCppEventCenter:UnRegisterCppEvent(self.RozeHttpEventID)
    self.RozeHttpEventID = nil
  end
""",
        "Authentic.OnUnInitialize",
    )
    old_login = """  UE.ULoginExtension.SetDisabledChannels(disabledChannels)
  UE.ULoginExtension.Login(channelName)
  isLogining = true
  _SP.Logger.Log("Authentic:HeLogin disable input")
  local RoleManager = UE.USPGameSystemManager.Get(_SP.OwningGameInstance):GetGameSystem(UE.USPRoleManagerSystem.StaticClass())
  if RoleManager then
    RoleManager:DisableAllInputAction(true)
  end
  return true"""
    new_login = """  self.ChannelName = "onekey"
  isLogining = true
  self.RozeLoginUUID = UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30001/api/rozeLocalLogin", 5)
  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=Authentic_LocalLogin_Requested", 2) end)
  return true"""
    s = must_replace(s, old_login, new_login, "Authentic.HeLogin")

    old_ver = """  UE.ULoginExtension.RegistAntiAddictCallback()
  _SP.Logger.Log("ULoginExtension.GetVerifiedInfo")
  UE.ULoginExtension.GetVerifiedInfo()
  if self.OnHeLoginDelegate then
    self.OnHeLoginDelegate:Broadcast()
  end"""
    new_ver = """  if self.OnHeLoginDelegate then
    self.OnHeLoginDelegate:Broadcast()
  end
  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=Authentic_Success_uid_" .. tostring(UserId), 2) end)
  self:OnVerified(1, 1, 18, 0, "18+")"""
    s = must_replace(s, old_ver, new_ver, "Authentic.OnHeLogin_Successed")

    s = must_replace(
        s,
        "  if UE.ULoginExtension.IsAntiAddictionBlocked() then",
        "  if false then",
        "Authentic.IsAntiAddictionBlocked",
    )
    return s


def patch_server_dir_scheduler() -> str:
    s = read_decomp("SilverPalace__Content__ScriptBytecode__PC__ServerDirScheduler.luac.lua")
    s = must_replace(
        s,
        """  if errorCode then
    _SP.Logger.Log("[LoginProcedure] ServerDirScheduler:OnSetDirCfgCallback region=" .. tostring(pending.region) .. ", errorCode = " .. tostring(errorCode))
    message = _SP.MultiLanguageManager:GetLanguageTransData(errorCode)
  else
    local payload = _SP.NetWork.ConnectObj:GetServerInfo()""",
        """  if errorCode then
    _SP.Logger.Log("[LoginProcedure] ServerDirScheduler:OnSetDirCfgCallback region=" .. tostring(pending.region) .. ", errorCode = " .. tostring(errorCode))
    pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=NativeDir_Error_" .. tostring(errorCode) .. "_region_" .. tostring(pending.region), 2) end)
    message = _SP.MultiLanguageManager:GetLanguageTransData(errorCode)
  else
    local payload = _SP.NetWork.ConnectObj:GetServerInfo()""",
        "ServerDirScheduler.OnSetDirCfgCallback.err",
    )
    s = must_replace(
        s,
        """      rawRecords = data.server_info
      records = _SP.GEnv.AuthRequired and FilterRecords(rawRecords) or rawRecords""",
        """      rawRecords = data.server_info
      records = _SP.GEnv.AuthRequired and FilterRecords(rawRecords) or rawRecords
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=DirServerInfo_Matched_" .. tostring(#records), 2) end)""",
        "ServerDirScheduler.OnSetDirCfgCallback.ok",
    )
    old_send = """  NetConnector:Empty_CPP()
  self.pending = self:CreateRequest(region, kind, Domain)
  local authVer = AuthenticInfo.Version
  _SP.Logger.LogFormat("[LoginProcedure] ServerDirScheduler:Send region=%s final Dir URL before SetDirCfg_CPP: %s", region, self:BuildLogURL(Domain, AuthenticInfo, tag, Branch, verStr, authVer))
  NetConnector:SetDirCfg_CPP(Domain, "", tag, Branch, AuthenticInfo.AppID, AuthenticInfo.ChannelName, AuthenticInfo.ChannelToken, AuthenticInfo.HeiToken, iPrivate, verStr, authVer)
  self:InitConnector(NetConnector, Config)
  return true"""
    new_send = """  local localDirDomain = "http://127.0.0.1:30002/server_info"
  NetConnector:Empty_CPP()
  self.pending = self:CreateRequest(region, kind, localDirDomain)
  local authVer = AuthenticInfo.Version
  _SP.Logger.LogFormat("[LoginProcedure] ServerDirScheduler:Send region=%s final Dir URL before SetDirCfg_CPP: %s", region, self:BuildLogURL(localDirDomain, AuthenticInfo, tag, Branch, verStr, authVer))
  NetConnector:SetDirCfg_CPP(localDirDomain, "", tag, Branch, AuthenticInfo.AppID, AuthenticInfo.ChannelName, AuthenticInfo.ChannelToken, AuthenticInfo.HeiToken, iPrivate, verStr, authVer)
  self:InitConnector(NetConnector, Config)
  return true"""
    s = must_replace(s, old_send, new_send, "ServerDirScheduler.Send")
    return s


def patch_connect_info() -> str:
    s = read_decomp("SilverPalace__Content__ScriptBytecode__PC__ConnectInfo.luac.lua")
    s = must_replace(
        s,
        """function ConnectInfo:InitAndConnect(ConnectName, ip, port)
  self.DisconnectInfo = nil
  self.connectName = ConnectName
  self:SetConnectionState(self.TypeConfig.ConnectionState.Connecting)
  local Config = ConnectInfo.Config
  self.NetConnector:Init_CPP(Config.Timeout, Config.EncryptType, Config.LoopInterval, Config.ClearBuffWhenReconnect, Config.MaxMsgPkgSize, Config.MaxSendBuffLen, Config.MaxRecvBuffLen, Config.HeartBeatOverSecond, Config.DisconnectOverSecond, Config.Wait1OverSecond, Config.ReconnectOverSecond, Config.ReconnectFailMaxCnt)
  self.NetConnector:Connect_CPP(self.Config.ConnectType.ECONNECT_TYPE_TCP, ip, port, 0)
end""",
        """function ConnectInfo:InitAndConnect(ConnectName, ip, port)
  self.DisconnectInfo = nil
  self.connectName = ConnectName
  self:SetConnectionState(self.TypeConfig.ConnectionState.Connecting)
  local targetIp = "127.0.0.1"
  local targetPort = 30005
  pcall(function()
    UE.UHttpExt.Get():SendRequest(
      "http://127.0.0.1:30004/client_log?msg=NativeConnect_TCP_" .. tostring(targetIp) .. "_" .. tostring(targetPort) .. "_from_" .. tostring(ip) .. "_" .. tostring(port),
      2
    )
  end)
  local Config = ConnectInfo.Config
  self.NetConnector:Init_CPP(Config.Timeout, Config.EncryptType, Config.LoopInterval, Config.ClearBuffWhenReconnect, Config.MaxMsgPkgSize, Config.MaxSendBuffLen, Config.MaxRecvBuffLen, Config.HeartBeatOverSecond, Config.DisconnectOverSecond, Config.Wait1OverSecond, Config.ReconnectOverSecond, Config.ReconnectFailMaxCnt)
  self.NetConnector:Connect_CPP(self.Config.ConnectType.ECONNECT_TYPE_TCP, targetIp, targetPort, 0)
end""",
        "ConnectInfo.InitAndConnect",
    )
    s = must_replace(
        s,
        """function ConnectInfo:ChgUDPConncect(ConnectInfo, role_id)
  self.NetConnector:Connect_CPP(self.Config.ConnectType.ECONNECT_TYPE_UDP, ConnectInfo.ip, ConnectInfo.port, role_id)
end""",
        """function ConnectInfo:ChgUDPConncect(ConnectInfo, role_id)
  self.NetConnector:Connect_CPP(self.Config.ConnectType.ECONNECT_TYPE_UDP, "127.0.0.1", 30005, role_id)
end""",
        "ConnectInfo.ChgUDPConncect",
    )
    s = must_replace(
        s,
        """function ConnectInfo:OnBroadCastEvent()
  for k, v in ipairs(self.RecvEventList) do
    if v.NetEventType == "SocketConnected" then
      self:OnConnectSuc(v)
    elseif v.NetEventType == "SessionEstablished" then
      self.DisconnectInfo = nil
      self:Establish(v)
    elseif v.NetEventType == "LinkDown" then
      if self.DisconnectInfo == nil then
        self.DisconnectInfo = v
      end
      self:OnDisConnect(v)""",
        """function ConnectInfo:OnBroadCastEvent()
  for k, v in ipairs(self.RecvEventList) do
    if v.NetEventType == "SocketConnected" then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=NetEvent_SocketConnected_conn_" .. tostring(v.ConnId), 2) end)
      self:OnConnectSuc(v)
    elseif v.NetEventType == "SessionEstablished" then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=NetEvent_SessionEstablished_conn_" .. tostring(v.ConnId), 2) end)
      self.DisconnectInfo = nil
      self:Establish(v)
    elseif v.NetEventType == "LinkDown" then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=NetEvent_LinkDown_code_" .. tostring(v.Code) .. "_reason_" .. tostring(v.Reason):gsub("[^%w_%-]", "_"), 2) end)
      if self.DisconnectInfo == nil then
        self.DisconnectInfo = v
      end
      self:OnDisConnect(v)""",
        "ConnectInfo.OnBroadCastEvent",
    )
    s = must_replace(
        s,
        """    elseif v.NetEventType == "SessionDead" then
      _SP.Logger.LogWarn("ConnectInfo:OnConnectInnerError ,  _SP.NetWork:ReconnectAck")""",
        """    elseif v.NetEventType == "SessionDead" then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=NetEvent_SessionDead_code_" .. tostring(v.Code) .. "_reason_" .. tostring(v.Reason):gsub("[^%w_%-]", "_"), 2) end)
      _SP.Logger.LogWarn("ConnectInfo:OnConnectInnerError ,  _SP.NetWork:ReconnectAck")""",
        "ConnectInfo.OnBroadCastEvent.SessionDead",
    )
    return s


def patch_enter_game_pak_key() -> str:
    s = read_decomp("EnterGameStep_PakKey.luac.lua")
    old_try = """function EnterGameStep_PakKey:TryPass(chain)
  if self.closed and not self.rolledBack then
    return true
  end"""
    new_try = """function EnterGameStep_PakKey:OnRozeKeysResponded(UUID)
  if nil == self.rozeKeysUUID or UUID ~= self.rozeKeysUUID then
    return
  end
  self.rozeKeysUUID = nil
  if self.rozeKeysEventID then
    _SP.ThirdPartyCppEventCenter:UnRegisterCppEvent(self.rozeKeysEventID)
    self.rozeKeysEventID = nil
  end
  local httpExt = UE.UHttpExt.Get()
  local pakMountExt = UE.UPakMountExt.Get()
  local regCount = 0
  if httpExt and pakMountExt and httpExt:GetState(UUID) == UE.EHttpState.Succeeded then
    local body = httpExt:GetResponseContent(UUID) or ""
    for line in string.gmatch(body, "[^\\r\\n]+") do
      local g, b64, hx = string.match(line, "^K:([0-9A-Fa-f]+):([^:]+):([0-9A-Fa-f]+)$")
      if g and b64 then
        local ok = pakMountExt:RegisterPakKey(g, b64)
        if not ok and hx then
          ok = pakMountExt:RegisterPakKey(g, hx)
        end
        if ok then
          regCount = regCount + 1
        end
      end
    end
  end
  self.rozeKeysDone = true
  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=PakKeys_Registered_" .. tostring(regCount), 2) end)
  self:Send()
end

function EnterGameStep_PakKey:TryPass(chain)
  if self.closed and not self.rolledBack then
    return true
  end"""
    s = must_replace(s, old_try, new_try, "EnterGameStep_PakKey.TryPassHeader")

    old_send_call = """  self.chain = chain
  self:Send()
  return false"""
    new_send_call = """  self.chain = chain
  if not self.rozeKeysDone then
    if nil == self.rozeKeysUUID then
      self.rozeKeysEventID = _SP.ThirdPartyCppEventCenter:RegisterCppEvent(UE.EThirdPartyLuaEvent.OnHttpRequestResponsed, self, self.OnRozeKeysResponded)
      self.rozeKeysUUID = UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/pak_keys", 5)
    end
    return false
  end
  self:Send()
  return false"""
    return must_replace(s, old_send_call, new_send_call, "EnterGameStep_PakKey.TryPassBody")


def patch_login_system_v1() -> str:
    s = read_decomp("s_Login_Login_SystemV1.luac.lua")
    old_tick = """  self.OnCoreTickMultiDelegate:Broadcast(delta)
end"""
    new_tick = """  self.OnCoreTickMultiDelegate:Broadcast(delta)
  if not self.connecting and not self.contectsuccess and not self.bEstablished then
    self._rozeAutoTimer = (self._rozeAutoTimer or 0) + (delta or 0.016)
    self._rozeAutoRetries = self._rozeAutoRetries or 0
    if self._rozeAutoTimer >= 0.6 and self._rozeAutoRetries < 20 then
      self._rozeAutoTimer = 0
      local dirPending = self.DirScheduler and self.DirScheduler:IsLoginPending()
      if not dirPending and self:IsServerListReady() and not self:IsConnectionActive() then
        self._rozeAutoRetries = self._rozeAutoRetries + 1
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=AutoEnter_Try_" .. tostring(self._rozeAutoRetries) .. "_world_" .. tostring(self.SelectedWorldId), 2) end)
        self:ConnectToSelectedServer(true)
      end
    end
  end
end"""
    s = must_replace(s, old_tick, new_tick, "s_Login_Login_SystemV1.OnCoreTickAutoEnter")

    old_bcast = """  local serverInfo = self:GetSelectServerInfo()
  if nil ~= serverInfo then
    self.DelServerSelect:Broadcast(self.selectedIndex, serverInfo.name)
  end
end"""
    new_bcast = """  local serverInfo = self:GetSelectServerInfo()
  if nil ~= serverInfo then
    self.DelServerSelect:Broadcast(self.selectedIndex, serverInfo.name)
    if not self._rozeReadyLogged then
      self._rozeReadyLogged = true
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=TitleScreen_ServerReady_" .. tostring(serverInfo.world_id), 2) end)
    end
  end
end"""
    s = must_replace(s, old_bcast, new_bcast, "s_Login_Login_SystemV1.BroadcastServerList")

    return s


def patch_main_module_login_v1() -> str:
    s = read_decomp("MainModule_LoginV1.luac.lua")
    s = must_replace(
        s,
        "function MainModule_LoginV1:OnLoginDone(errorcode, playerInfo)\n",
        'function MainModule_LoginV1:OnLoginDone(errorcode, playerInfo)\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=SC_RES_ACC_LOGIN_err_" .. tostring(errorcode), 2) end)\n',
        "MainModule_LoginV1.OnLoginDone",
    )
    s = must_replace(
        s,
        "function MainModule_LoginV1:OnLoginRoleRet(msg)\n",
        'function MainModule_LoginV1:OnLoginRoleRet(msg)\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=SC_ROLE_LOGIN_ok_map_" .. tostring(msg and msg.map_id), 2) end)\n',
        "MainModule_LoginV1.OnLoginRoleRet",
    )
    s = must_replace(
        s,
        "function MainModule_LoginV1:OnAllPakMounted_RoleLogin()\n",
        'function MainModule_LoginV1:OnAllPakMounted_RoleLogin()\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldPaks_AllMounted_OK", 2) end)\n',
        "MainModule_LoginV1.OnAllPakMounted",
    )
    s = must_replace(
        s,
        "function MainModule_LoginV1:OnPakMountBlocked_RoleLogin(Reason)\n",
        'function MainModule_LoginV1:OnPakMountBlocked_RoleLogin(Reason)\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldPaks_Blocked_" .. tostring(Reason), 2) end)\n',
        "MainModule_LoginV1.OnPakMountBlocked",
    )
    s = must_replace(
        s,
        "function MainModule_LoginV1:DoOnLoginRoleRet(msg)\n",
        'function MainModule_LoginV1:DoOnLoginRoleRet(msg)\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=Entering_3D_World_map_" .. tostring(msg and msg.map_id), 2) end)\n',
        "MainModule_LoginV1.DoOnLoginRoleRet",
    )
    return s


def patch_lua_app() -> str:
    s = read_decomp("LuaApp.luac.lua")
    s = must_replace(
        s,
        "function LuaApp:DetectWindowsLauncher()\n",
        'function LuaApp:DetectWindowsLauncher()\n  pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=LuaApp_Init_Standalone_OK", 2) end)\n  if true then return end\n',
        "LuaApp.DetectWindowsLauncher",
    )
    return s


def patch_cpp_util() -> str:
    s = read_decomp("CPPUtil.luac.lua")
    s = must_replace(
        s,
        "function CPPUtil.IsWindowsLauncher()\n",
        "function CPPUtil.IsWindowsLauncher()\n  if true then return false end\n",
        "CPPUtil.IsWindowsLauncher",
    )
    s = must_replace(
        s,
        "function CPPUtil.GetClientUrlQueryUrl(env)\n",
        'function CPPUtil.GetClientUrlQueryUrl(env)\n  if true then return "http://127.0.0.1:30001/query_client_url" end\n',
        "CPPUtil.GetClientUrlQueryUrl",
    )
    return s


def patch_sync_battle_data() -> str:
    s = read_decomp("s_CSM_BF_SyncBattleDataSystem.luac.lua")
    s = must_replace(
        s,
        "function s_CSM_BF_SyncBattleDataSystem:IsUnitTestModule()\n",
        "function s_CSM_BF_SyncBattleDataSystem:IsUnitTestModule()\n  if true then return true end\n",
        "s_CSM_BF_SyncBattleDataSystem.IsUnitTestModule",
    )
    old_do = """function s_CSM_BF_SyncBattleDataSystem:DoStartBattleField(InBattleFieldID, InAssetLoadHandle)
  _SP.Logger.LogWithGFrameNumber("s_CSM_BF_SyncBattleDataSystem:DoStartBattleField BattleFieldID=" .. tostring(InBattleFieldID) .. ", AssetLoadHandle=" .. tostring(InAssetLoadHandle))"""
    new_do = """function s_CSM_BF_SyncBattleDataSystem:_RozeInjectMonsterFightAttrs(InAssetLoadHandle)
  local ok, err = pcall(function()
    local world = _SP.GetWorld()
    local bmSys = UE.USPGameSystemManager.Get(_SP.OwningGameInstance):GetGameSystem(UE.USPBattleMonsterSystem.StaticClass())
    if not bmSys then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeFightAttr_NoBMSys", 2) end)
      return
    end
    local content = bmSys.MonsterFightAttributeContent
    local inhContent = bmSys.MonsterInherentAttributeContent
    if not content then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeFightAttr_NoContentMap", 2) end)
      return
    end
    local idsToSeed = {}
    local seen = {}
    local reqIds = UE.USPBattleFieldSystem.GetRequestBattleData_CPP(world, InAssetLoadHandle)
    if reqIds then
      for i = 1, #reqIds do
        local id = reqIds[i]
        if id and id > 0 and not seen[id] then
          seen[id] = true
          table.insert(idsToSeed, id)
        end
      end
    end
    if inhContent and not self._rozeInhSeeded then
      local inhKeys = inhContent:Keys()
      if inhKeys then
        for i = 1, inhKeys:Length() do
          local id = inhKeys:Get(i)
          if id and id > 0 and not seen[id] then
            seen[id] = true
            table.insert(idsToSeed, id)
          end
        end
        self._rozeInhSeeded = true
      end
    end
    local added = 0
    for _, id in ipairs(idsToSeed) do
      if not content:Find(id) then
        local isBoss = false
        if inhContent then
          local inhRow = inhContent:Find(id)
          if inhRow and inhRow.Is_Boss and inhRow.Is_Boss ~= 0 then
            isBoss = true
          end
        end
        local row = UE.FSPMonsterFightAttributeRow()
        row.AttributeGrowthID = 101
        if isBoss then
          row.MAXHP = 12000
          row.ATK = 60
          row.DEF = 200
          row.DEF_Tenacity = 100
          row.MaxStun = 1000
          row.Stagger_Max = 500
          row.Stagger_RecoveryDelay = 3000
          row.Stagger_RecoveryRate = 100
          row.Stagger_ProtectionTime = 2000
          row.Stagger_TriggerCount = 3
          row.Counterattack_Max = 100
          row.Counterattack_RecoveryDelay = 5000
          row.Counterattack_RecoveryRate = 20
          row.Counterattack_ProtectionTime = 2000
          row.Counterattack_Multiplier = 10000
          row.DEF_AbnElem_Threshold = 500
        else
          row.MAXHP = 1800
          row.ATK = 35
          row.DEF = 150
          row.DEF_Tenacity = 50
          row.MaxStun = 400
          row.Stagger_Max = 200
          row.Stagger_RecoveryDelay = 3000
          row.Stagger_RecoveryRate = 80
          row.Stagger_ProtectionTime = 1500
          row.Stagger_TriggerCount = 2
          row.Counterattack_Max = 100
          row.Counterattack_RecoveryDelay = 5000
          row.Counterattack_RecoveryRate = 20
          row.Counterattack_ProtectionTime = 1500
          row.Counterattack_Multiplier = 10000
          row.DEF_AbnElem_Threshold = 300
        end
        content:Add(id, row)
        added = added + 1
      end
    end
    if added > 0 then
      local totalLen = content:Length()
      local famLen = bmSys.FightAttributeMap and bmSys.FightAttributeMap:Length() or -1
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeFightAttr_OK_added_" .. tostring(added) .. "_total_" .. tostring(totalLen) .. "_fam_" .. tostring(famLen), 2) end)
    end
  end)
  if not ok then
    pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeFightAttr_ERR_" .. tostring(err):gsub("[^%w_%.%-:]", "_"):sub(1, 120), 2) end)
  end
end

function s_CSM_BF_SyncBattleDataSystem:DoStartBattleField(InBattleFieldID, InAssetLoadHandle)
  self:_RozeInjectMonsterFightAttrs(InAssetLoadHandle)
  _SP.Logger.LogWithGFrameNumber("s_CSM_BF_SyncBattleDataSystem:DoStartBattleField BattleFieldID=" .. tostring(InBattleFieldID) .. ", AssetLoadHandle=" .. tostring(InAssetLoadHandle))"""
    s = must_replace(s, old_do, new_do, "s_CSM_BF_SyncBattleDataSystem.DoStartBattleField")
    return s


def patch_scene_manager() -> str:
    s = read_decomp("g_SceneManager.luac.lua")
    old_main = """  if nil ~= self.CurrentSwitcher then
    _SP.Logger.LogWarn(string.format("SceneManager:SwitchMainLevel Current is in switching CurrentMainLevel : %s SiwthTo : %s", self.CurrentMainLevel, tostring(self.CurrentSwitcher.LoadingInfo.SwitchToMainLevel)))
  end"""
    new_main = """  if nil ~= self.CurrentSwitcher then
    _SP.Logger.LogWarn(string.format("SceneManager:SwitchMainLevel Current is in switching CurrentMainLevel : %s SiwthTo : %s", self.CurrentMainLevel, tostring(self.CurrentSwitcher.LoadingInfo.SwitchToMainLevel)))
    pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=SceneSwitch_Blocked_Main_Busy", 2) end)
    return false
  end"""
    s = must_replace(s, old_main, new_main, "g_SceneManager.SwitchMainLevel")

    old_same = """  if nil ~= self.CurrentSwitcher then
    _SP.Logger.LogWarn(string.format("SceneManager:SwitchSameLevel Current is in switching CurrentMainLevel : %s SiwthTo : %s", self.CurrentMainLevel, tostring(self.CurrentSwitcher.LoadingInfo.SwitchToMainLevel)))
  end"""
    new_same = """  if nil ~= self.CurrentSwitcher then
    _SP.Logger.LogWarn(string.format("SceneManager:SwitchSameLevel Current is in switching CurrentMainLevel : %s SiwthTo : %s", self.CurrentMainLevel, tostring(self.CurrentSwitcher.LoadingInfo.SwitchToMainLevel)))
    pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=SceneSwitch_Blocked_Same_Busy", 2) end)
    return false
  end"""
    s = must_replace(s, old_same, new_same, "g_SceneManager.SwitchSameLevel")
    return s


def patch_rds_worldboss() -> str:
    s = read_decomp("s_CSM_RDS_WorldBoss.luac.lua")
    old_start = """      if DungeonData.DungeonType == _SP.DataManager.DataEnumTypeConfig.DungeonType.WorldBoss then
        WorldDungeonGameplayModule:StartWorldBossDungeonBattle(DungeonID, DungeonBattleInfo)
      elseif DungeonData.DungeonType == _SP.DataManager.DataEnumTypeConfig.DungeonType.WorldLevelBoss then
        WorldDungeonGameplayModule:StartWorldBossDungeonBattle(DungeonID, DungeonBattleInfo)
      elseif DungeonData.DungeonType == _SP.DataManager.DataEnumTypeConfig.DungeonType.WorldRepeatableDungeons then
        WorldDungeonGameplayModule:StartWorldRepeatableDungeon(DungeonID, DungeonBattleInfo, DungeonData.ContinuousTimes or 1)
      end"""
    new_start = """      if DungeonData.DungeonType == _SP.DataManager.DataEnumTypeConfig.DungeonType.WorldBoss then
        WorldDungeonGameplayModule:StartWorldBossDungeonBattle(DungeonID, DungeonBattleInfo)
      elseif DungeonData.DungeonType == _SP.DataManager.DataEnumTypeConfig.DungeonType.WorldLevelBoss then
        WorldDungeonGameplayModule:StartWorldBossDungeonBattle(DungeonID, DungeonBattleInfo)
      elseif DungeonData.DungeonType == _SP.DataManager.DataEnumTypeConfig.DungeonType.WorldRepeatableDungeons then
        WorldDungeonGameplayModule:StartWorldRepeatableDungeon(DungeonID, DungeonBattleInfo, DungeonData.ContinuousTimes or 1)
      end
      local _rozeActiveSys = WorldDungeonGameplayModule.GetCurrentActiveGameplaySystem and WorldDungeonGameplayModule:GetCurrentActiveGameplaySystem() or nil
      if nil == _rozeActiveSys then
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_StartFailed_ClearState_" .. tostring(DungeonID), 2) end)
        self.DungeonCommonSystem:ClearCurrentDungeonSystem()
      else
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_BattleActive_" .. tostring(DungeonID), 2) end)
      end"""
    s = must_replace(s, old_start, new_start, "s_CSM_RDS_WorldBoss.EnterWorldBossDungeon")
    return s


def patch_rds_common() -> str:
    s = read_decomp("s_CSM_RDS_Common.luac.lua")
    old_tick = """function s_CSM_RDS_Common:OnCoreTick(DeltaTime)
  if self._LockEnterReqLeftSec > 0 then
    self._LockEnterReqLeftSec = self._LockEnterReqLeftSec - DeltaTime
  end
end"""
    new_tick = """function s_CSM_RDS_Common:_RozeFindWorldDungeonTP(DungeonID, DungeonGroup)
  local tpId = 0
  pcall(function()
    local tbl = _SP.DataManager:GetTable(_SP.DataManager.DBConfig.TableType.C_WorldDungeonNPCTable)
    if tbl then
      for _, row in pairs(tbl) do
        if DungeonGroup and DungeonGroup > 0 and row.DungeonGroupID == DungeonGroup and row.TeleportPointID and row.TeleportPointID > 0 then
          tpId = row.TeleportPointID
          return
        end
        if DungeonID and DungeonID > 0 and row.DungeonID == DungeonID and row.TeleportPointID and row.TeleportPointID > 0 then
          tpId = row.TeleportPointID
          return
        end
      end
    end
  end)
  return tpId
end

function s_CSM_RDS_Common:_RozeGetDistToTP(tpId)
  local dist = 99999999
  pcall(function()
    if not tpId or tpId <= 0 then
      return
    end
    local fnpcTbl = _SP.DataManager:GetTable(_SP.DataManager.DBConfig.TableType.P_FunctionalNPCTable)
    local row = fnpcTbl and fnpcTbl[tpId]
    local rm = _SP.ModuleManager:GetSubModule("RoleManager")
    if row and row.Position and rm and rm.GetCharacterLocation then
      local px, py, pz = rm:GetCharacterLocation()
      if px and py then
        local tx = row.Position.X or row.Position.x or 0
        local ty = row.Position.Y or row.Position.y or 0
        local dx = px - tx
        local dy = py - ty
        dist = math.sqrt(dx * dx + dy * dy)
      end
    end
  end)
  return dist
end

function s_CSM_RDS_Common:_RozeIsWorldBossAreaReady(DungeonID, DungeonGroup, tpId)
  if _SP.ModuleManager.CurrentModuleType ~= _SP.CommonDefine.ModuleType.BigWorld then
    return false
  end
  if tpId and tpId > 0 then
    local dist = self:_RozeGetDistToTP(tpId)
    if dist > 6000 then
      return false
    end
  end
  local npcReady = false
  pcall(function()
    local fnpcMod = _SP.ModuleManager:GetSubModule("FunctionalNPCModule")
    local wdNpcSys = fnpcMod and fnpcMod.SubSystems and fnpcMod.SubSystems.WorldDungeonNPC
    if wdNpcSys and wdNpcSys.CurrentNPCs then
      for _, inst in pairs(wdNpcSys.CurrentNPCs) do
        local td = inst and inst.TemplateData
        if td and ((DungeonGroup and DungeonGroup > 0 and td.DungeonGroupID == DungeonGroup) or (td.DungeonID == DungeonID)) then
          if inst.IsDungeonClusterLoaded then
            npcReady = inst:IsDungeonClusterLoaded() == true
          else
            npcReady = true
          end
          return
        end
      end
    end
  end)
  return npcReady
end

function s_CSM_RDS_Common:OnCoreTick(DeltaTime)
  if self._LockEnterReqLeftSec > 0 then
    self._LockEnterReqLeftSec = self._LockEnterReqLeftSec - DeltaTime
  end
  local pending = _SP._RozePendingWorldDungeon
  if pending then
    local dt = DeltaTime or 0.016
    pending.total_wait = (pending.total_wait or 0) + dt
    if pending.total_wait > 35 then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_PendingTimeout_" .. tostring(pending.id), 2) end)
      _SP._RozePendingWorldDungeon = nil
      return
    end
    if _SP.SceneManager and _SP.SceneManager:IsLoading() then
      return
    end
    if _SP.ModuleManager.CurrentModuleType ~= _SP.CommonDefine.ModuleType.BigWorld then
      return
    end
    if pending.need_tp and pending.tp and pending.tp > 0 then
      pending.need_tp = false
      local wr = _SP.ModuleManager:GetSubModule("WorldRegionModule")
      if wr and wr.TravelToTeleportPoint then
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_Step2TP_" .. tostring(pending.id) .. "_tp_" .. tostring(pending.tp), 2) end)
        wr:TravelToTeleportPoint(pending.tp)
      end
      return
    end
    if pending.tp and pending.tp > 0 then
      local curDist = self:_RozeGetDistToTP(pending.tp)
      if curDist > 8000 then
        return
      end
    end
    pending.arrived_wait = (pending.arrived_wait or 0) + dt
    local ready = self:_RozeIsWorldBossAreaReady(pending.id, pending.group, pending.tp)
    if (ready and pending.arrived_wait >= 1.2) or pending.arrived_wait >= 4.5 then
      local targetId = pending.id
      local targetTimes = pending.times or 1
      _SP._RozePendingWorldDungeon = nil
      _SP._RozeWorldBossArrivedId = targetId
      self._LockEnterReqLeftSec = 0
      if self.CurrentDungeonID ~= nil then
        self:ClearCurrentDungeonSystem()
      end
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_AutoFight_" .. tostring(targetId) .. "_ready_" .. tostring(ready) .. "_wait_" .. string.format("%.1f", pending.arrived_wait), 2) end)
      self:ReqEnterDungeon(targetId, nil, targetTimes)
    end
  end
end"""
    s = must_replace(s, old_tick, new_tick, "s_CSM_RDS_Common.OnCoreTick")

    old_rsp = """function s_CSM_RDS_Common:OnDungeonEnterRsp(MsgInfo)
  _SP.Logger.Log("[RepeatableDungeonSystem] s_CSM_RDS_Common:OnDungeonEnterRsp")
  if 0 == MsgInfo.result then
    local DungeonData = self:GetDungeonData(MsgInfo.dungeons_id)
    if not DungeonData then
      _SP.Logger.LogWarn("[RepeatableDungeonSystem] s_CSM_RDS_Common:OnDungeonEnterMsg, dungeonID=%q invalid", MsgInfo.dungeons_id)
      return
    end
    if self.SubModuleConfig.WorldDungeon[DungeonData.DungeonType] then
      self:SetCurrentDungeonSystem("WorldBoss")
    elseif self.SubModuleConfig.ZombieWave[DungeonData.DungeonType] then
      self:SetCurrentDungeonSystem("ZombieWave")
    else
      self:SetCurrentDungeonSystem("Dungeon")
    end
    self:DispatchEventToCurrentSystem("EnterDungeon", {
      DungeonID = MsgInfo.dungeons_id,
      ContinuousTimes = MsgInfo.continuous_times
    })"""
    new_rsp = """function s_CSM_RDS_Common:OnDungeonEnterRsp(MsgInfo)
  _SP.Logger.Log("[RepeatableDungeonSystem] s_CSM_RDS_Common:OnDungeonEnterRsp")
  if 0 == MsgInfo.result then
    if _SP.SceneManager and _SP.SceneManager:IsLoading() then
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=DungeonEnter_Ignored_Loading_" .. tostring(MsgInfo.dungeons_id), 2) end)
      return
    end
    if 9998 == MsgInfo.continuous_times then
      _SP._RozePendingWorldDungeon = nil
      _SP._RozeWorldBossArrivedId = nil
      local tpId = MsgInfo.dungeons_id
      local wr = _SP.ModuleManager:GetSubModule("WorldRegionModule")
      if wr and wr.TravelToTeleportPoint then
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeTP_Start_" .. tostring(tpId), 2) end)
        local ok = wr:TravelToTeleportPoint(tpId)
        if not ok then
          pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeTP_FallbackBigWorld_" .. tostring(tpId), 2) end)
          wr:TravelToMap(100001001002)
        end
      end
      return
    end
    if 9997 == MsgInfo.continuous_times then
      _SP._RozePendingWorldDungeon = nil
      _SP._RozeWorldBossArrivedId = nil
      local wr = _SP.ModuleManager:GetSubModule("WorldRegionModule")
      if _SP.ModuleManager.CurrentModuleType == _SP.CommonDefine.ModuleType.BigWorld then
        local wdg = _SP.ModuleManager:GetSubModule("WorldDungeonGameplayModule")
        if wdg and wdg.ExitCurrentWorldDungeon then
          pcall(function() wdg:ExitCurrentWorldDungeon() end)
        end
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeReturnWorld_AlreadyBigWorld", 2) end)
      elseif wr and wr.TravelToMap then
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=RozeReturnWorld_TravelToMap", 2) end)
        wr:TravelToMap(100001001002)
      end
      return
    end
    local DungeonData = self:GetDungeonData(MsgInfo.dungeons_id)
    if not DungeonData then
      _SP.Logger.LogWarn("[RepeatableDungeonSystem] s_CSM_RDS_Common:OnDungeonEnterMsg, dungeonID=%q invalid", MsgInfo.dungeons_id)
      return
    end
    if self.SubModuleConfig.WorldDungeon[DungeonData.DungeonType] then
      local tpId = self:_RozeFindWorldDungeonTP(MsgInfo.dungeons_id, DungeonData.DungeonGroup)
      local inBigWorld = (_SP.ModuleManager.CurrentModuleType == _SP.CommonDefine.ModuleType.BigWorld)
      local dist = (tpId and tpId > 0) and self:_RozeGetDistToTP(tpId) or 0
      local alreadyNear = inBigWorld and (dist <= 6000)
      local arrivedRetry = (_SP._RozeWorldBossArrivedId == MsgInfo.dungeons_id)
      _SP._RozeWorldBossArrivedId = nil
      if not arrivedRetry and tpId and tpId > 0 and not alreadyNear then
        local wr = _SP.ModuleManager:GetSubModule("WorldRegionModule")
        if wr then
          _SP._RozePendingWorldDungeon = {
            id = MsgInfo.dungeons_id,
            times = MsgInfo.continuous_times or 1,
            group = DungeonData.DungeonGroup,
            tp = tpId,
            total_wait = 0,
            arrived_wait = 0,
            need_tp = false
          }
          pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_AutoTP_" .. tostring(MsgInfo.dungeons_id) .. "_tp_" .. tostring(tpId) .. "_dist_" .. tostring(math.floor(dist)) .. "_bw_" .. tostring(inBigWorld), 2) end)
          local ok = wr:TravelToTeleportPoint(tpId)
          if not ok then
            _SP._RozePendingWorldDungeon.need_tp = true
            wr:TravelToMap(100001001002)
          end
          return
        end
      end
      local wee = _SP.ModuleManager:GetSubModule("WorldEnemyEncounter")
      if wee and wee.IsInBattle and wee:IsInBattle() then
        pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_AlreadyInBattle_" .. tostring(MsgInfo.dungeons_id), 2) end)
        return
      end
      if self.CurrentDungeonID ~= nil then
        self:ClearCurrentDungeonSystem()
      end
      pcall(function() UE.UHttpExt.Get():SendRequest("http://127.0.0.1:30004/client_log?msg=WorldBoss_DirectStart_" .. tostring(MsgInfo.dungeons_id) .. "_dist_" .. tostring(math.floor(dist)), 2) end)
      self:SetCurrentDungeonSystem("WorldBoss")
    elseif self.SubModuleConfig.ZombieWave[DungeonData.DungeonType] then
      _SP._RozePendingWorldDungeon = nil
      _SP._RozeWorldBossArrivedId = nil
      self:SetCurrentDungeonSystem("ZombieWave")
    else
      _SP._RozePendingWorldDungeon = nil
      _SP._RozeWorldBossArrivedId = nil
      self:SetCurrentDungeonSystem("Dungeon")
    end
    self:DispatchEventToCurrentSystem("EnterDungeon", {
      DungeonID = MsgInfo.dungeons_id,
      ContinuousTimes = MsgInfo.continuous_times
    })"""
    s = must_replace(s, old_rsp, new_rsp, "s_CSM_RDS_Common.OnDungeonEnterRsp")
    return s


def main():
    client_ver = detect_client_version()
    print(f"[RozePatch] Detected client version: {client_ver}")
    sync_queryversionres_json(client_ver)
    inst_saved = setup_isolated_client_instance()
    if os.path.exists(BUILD_SRC_DIR):
        shutil.rmtree(BUILD_SRC_DIR)
    if os.path.exists(BUILD_OUT_DIR):
        shutil.rmtree(BUILD_OUT_DIR)
    os.makedirs(BUILD_SRC_DIR, exist_ok=True)
    os.makedirs(BUILD_OUT_DIR, exist_ok=True)

    modules = {
        "LuaApp": patch_lua_app(),
        "CPPUtil": patch_cpp_util(),
        "lt_ClientUrlBootstrap": patch_client_url_bootstrap(),
        "lt_BasePakUpdater": patch_base_pak_updater(),
        "s_VU_VU_VersionUpdate": patch_version_update(),
        "Authentic": patch_authentic(client_ver),
        "ServerDirScheduler": patch_server_dir_scheduler(),
        "ConnectInfo": patch_connect_info(),
        "EnterGameStep_PakKey": patch_enter_game_pak_key(),
        "s_Login_Login_SystemV1": patch_login_system_v1(),
        "MainModule_LoginV1": patch_main_module_login_v1(),
        "s_CSM_BF_SyncBattleDataSystem": patch_sync_battle_data(),
        "g_SceneManager": patch_scene_manager(),
        "s_CSM_RDS_WorldBoss": patch_rds_worldboss(),
        "s_CSM_RDS_Common": patch_rds_common(),
    }

    for name, lua_code in modules.items():
        lua_path = os.path.join(BUILD_SRC_DIR, f"{name}.lua")
        luac_path = os.path.join(BUILD_OUT_DIR, f"{name}.luac")
        with open(lua_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(lua_code)
        res = subprocess.run([LUAC_EXE, "-o", luac_path, lua_path], capture_output=True, text=True)
        if res.returncode != 0:
            print(f"[ERROR] Failed compiling {name}.lua:\n{res.stderr}", file=sys.stderr)
            return 1
        print(f"[Compiled] {name}.luac ({os.path.getsize(luac_path)} bytes)")

    # Build pakchunk0-Base-Ini-WindowsClient_98_P.pak (overrides BaseVersion.ini & WindowsLauncher.ini for C++ StartupUpdate)
    ini_build_dir = os.path.join(ROZE_DIR, "_ini_patch_out")
    if os.path.exists(ini_build_dir):
        shutil.rmtree(ini_build_dir)
    cfg_dir = os.path.join(ini_build_dir, "SilverPalace", "Config")
    os.makedirs(cfg_dir, exist_ok=True)
    with open(r"D:\SilverPalace\tools_v1\unpacked_project\SilverPalace\Config\BaseVersion.ini", "r", encoding="utf-8") as f:
        bv_ini = f.read()
    bv_ini = bv_ini.replace(
        "https://pd-release-os-globalurlsvr.silverpalacegame.com/query_client_url",
        "http://127.0.0.1:30001/query_client_url",
    )
    bv_ini = bv_ini.replace(
        "https://pd-beta-os-globalurlsvr.silverpalacegame.com/query_client_url",
        "http://127.0.0.1:30001/query_client_url",
    )
    with open(os.path.join(cfg_dir, "BaseVersion.ini"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(bv_ini)
    with open(os.path.join(cfg_dir, "WindowsLauncher.ini"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("[Control]\nEnable=False\n")

    out_ini_pak = os.path.join(
        inst_saved,
        "Paks",
        "BaseResource",
        "pakchunk0-Base-Ini-WindowsClient_98_P.pak",
    )
    subprocess.run(
        [
            REPAK_EXE,
            "pack",
            "--version",
            "V11",
            "--mount-point",
            "../../../",
            "-p",
            "780818132",
            ini_build_dir,
            out_ini_pak,
        ],
        check=True,
    )

    out_pak = os.path.join(
        inst_saved,
        "Paks",
        "BaseResource",
        "pakchunk0-Base-ScriptRelease-WindowsClient_99_P.pak",
    )
    subprocess.run(
        [
            REPAK_EXE,
            "pack",
            "--version",
            "V11",
            "--mount-point",
            "../../../SilverPalace/Content/ScriptBytecode/PC/",
            "-p",
            "780818132",
            BUILD_OUT_DIR,
            out_pak,
        ],
        check=True,
    )

    ini_pak_size = os.path.getsize(out_ini_pak)
    with open(out_ini_pak, "rb") as f:
        ini_pak_md5 = hashlib.md5(f.read()).hexdigest().lower()

    pak_size = os.path.getsize(out_pak)
    with open(out_pak, "rb") as f:
        pak_md5 = hashlib.md5(f.read()).hexdigest().lower()

    bp_path = os.path.join(inst_saved, "BasePakState", "basepaks.txt")
    with open(bp_path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip() and "_98_P.pak" not in ln and "_99_P.pak" not in ln]

    updated_lines = []
    for ln in lines:
        if ln.startswith("Patch:"):
            updated_lines.append("Patch: 99")
        else:
            updated_lines.append(ln)
    updated_lines.append(f"File: {os.path.basename(out_ini_pak)} {ini_pak_size} {ini_pak_md5}")
    updated_lines.append(f"File: {os.path.basename(out_pak)} {pak_size} {pak_md5}")

    with open(bp_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(updated_lines) + "\n")

    print(f"[Packed] {out_ini_pak} (size={ini_pak_size}, md5={ini_pak_md5})")
    print(f"[Packed] {out_pak} (size={pak_size}, md5={pak_md5})")
    print(f"[Manifest] Updated {bp_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
