# tools/ue_mcp_scan.py — 通过 UE 5.8 自带的 MCP 服务查询引擎功能（只读）
#
# 编辑器要先带这些参数启动（只在测试工程里用；参数只对这一次启动有效，不改 .uproject）：
#   -EnablePlugins=ModelContextProtocol,EditorToolset,ConfigSettingsToolset,PluginToolset,NiagaraToolsets
#   -ModelContextProtocolStartServer -ModelContextProtocolPort=8000
#   "-ini:Engine:[ConsoleVariables]:ModelContextProtocol.EnableAnalytics=0"
# 用法：
#   py -X utf8 tools/ue_mcp_scan.py toolsets                       列出工具集
#   py -X utf8 tools/ue_mcp_scan.py describe <工具集>              列出一个工具集里的工具和参数
#   py -X utf8 tools/ue_mcp_scan.py call <工具集> <工具> [JSON]    调一个查询类工具
#   py -X utf8 tools/ue_mcp_scan.py scan <输出.json>              把常用功能一次收齐
# 只连 127.0.0.1；名字不是查询类开头的工具一律拒绝（要改东西请走 ue_run.py）。
import json
import sys
import urllib.request

READ_ONLY = ("get", "list", "find", "search", "is", "has", "describe", "validate")


def is_read_only(tool):
    """get_x / ListX / IsEnabled … → True；set / create / execute_tool_script … → False"""
    name = tool.rsplit(".", 1)[-1]
    head = name.split("_")[0].lower() if "_" in name or name.islower() else ""
    if head:
        return head in READ_ONLY
    word = name[:1]
    for ch in name[1:]:
        if ch.isupper(): break
        word += ch
    return word.lower() in READ_ONLY


class Client:
    def __init__(self, port=8000, path="/mcp", timeout=50):
        self.url, self.timeout, self.sid, self.n = f"http://127.0.0.1:{int(port)}{path}", timeout, None, 0
        self.rpc("initialize", dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="mmdkit-scan", version="1")))
        self.rpc("notifications/initialized", None, notify=True)

    def rpc(self, method, params, notify=False):
        self.n += 1
        body = dict(jsonrpc="2.0", method=method)
        if params is not None: body["params"] = params
        if not notify: body["id"] = self.n
        head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.sid: head["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.url, json.dumps(body).encode("utf-8"), head)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            self.sid = r.headers.get("Mcp-Session-Id") or self.sid
            text = r.read().decode("utf-8")
        if notify or not text.strip(): return None
        if text.lstrip().startswith(("event:", "data:")):
            text = [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")][-1]
        out = json.loads(text)
        if "error" in out: raise RuntimeError(f"{method}: {out['error']}")
        return out.get("result")

    def _tool(self, name, args):
        r = self.rpc("tools/call", dict(name=name, arguments=args))
        text = "\n".join(c.get("text", "") for c in r.get("content", []))
        if r.get("isError"): raise RuntimeError(text)
        try: return json.loads(text)
        except ValueError: return text

    def toolsets(self): return self._tool("list_toolsets", {})
    def describe(self, toolset): return self._tool("describe_toolset", dict(toolset_name=toolset))

    def call(self, toolset, tool, args=None):
        if not is_read_only(tool): raise PermissionError(f"{tool} 不是查询类工具，扫描脚本不调用")
        return self._tool("call_tool", dict(toolset_name=toolset, tool_name=tool, arguments=args or {}))


OBJ = "editor_toolset.toolsets.object.ObjectTools"
CFG = "ConfigSettingsToolset.ConfigSettingsToolset"
# 和做 MMD 片子有关的引擎类；类名写错或没有时，扫描结果里会留下错误文字，不会中断
CLASSES = ["Engine.ToonProfile", "Engine.SubsurfaceProfile", "Engine.SpecularProfile", "Engine.Material", "Engine.MaterialParameterCollection",
           "Engine.DirectionalLightComponent", "Engine.SpotLightComponent", "Engine.PointLightComponent", "Engine.RectLightComponent", "Engine.SkyLightComponent",
           "Engine.ExponentialHeightFogComponent", "Engine.LocalFogVolumeComponent", "Engine.PostProcessComponent", "Engine.DecalComponent",
           "Engine.SceneCaptureComponent2D", "Engine.SkeletalMeshComponent", "Engine.StaticMeshComponent", "Engine.InstancedStaticMeshComponent",
           "CinematicCamera.CineCameraComponent", "Engine.MaterialExpressionSubstrateSlabBSDF", "Engine.MaterialExpressionSubstrateToonBSDF", "Engine.MaterialExpressionSubstrateThinFilm", "Engine.MaterialExpressionSubstrateSimpleClearCoatBSDF", "Engine.MaterialExpressionSubstrateVerticalLayering",
           "MovieRenderPipelineCore.MoviePipelineOutputSetting", "Engine.RendererSettings"]
BASES = dict(MaterialExpression="Engine.MaterialExpression", MovieSceneTrack="MovieScene.MovieSceneTrack", LightComponentBase="Engine.LightComponentBase",
             MoviePipelineSetting="MovieRenderPipelineCore.MoviePipelineSetting", MovieGraphNode="MovieRenderPipelineCore.MovieGraphNode")
CVARS = ["r.Substrate", "r.Toon", "r.MegaLights", "r.Lumen.Reflections", "r.Lumen.Translucency", "r.LensFlare", "r.Bloom", "r.Shadow.Virtual", "r.OIT", "r.HairStrands", "r.PathTracing", "r.VolumetricFog", "r.Water", "r.TSR", "r.SSS", "r.RayTracing.Shadows", "ModelContextProtocol."]


def scan(c):
    """把引擎功能的名字和说明收集成一个字典；单项失败记下错误继续"""
    def tr(f):
        try: return f()
        except Exception as e: return dict(error=str(e)[:300])
    ref = lambda p: dict(refPath=p)
    out = dict(classes={}, subclasses={}, cvars={})
    for n in CLASSES:
        m, k = n.split(".")
        out["classes"][n] = tr(lambda: c.call(OBJ, "list_properties", dict(instance=ref(f"/Script/{m}.Default__{k}"))))
    for k, n in BASES.items():
        out["subclasses"][k] = tr(lambda: c.call(OBJ, "search_subclasses", dict(base_class=ref(f"/Script/{n}"), class_name="")))
    for n in CVARS:
        out["cvars"][n] = tr(lambda: c.call("EditorToolset.EditorAppToolset", "SearchCVars", dict(name=n)))
    out["containers"] = tr(lambda: c.call(CFG, "ListContainers"))
    out["project_engine_sections"] = tr(lambda: c.call(CFG, "ListSections", dict(containerName="Project", categoryName="Engine")))
    out["rendering"] = tr(lambda: c.call(CFG, "GetSectionSchema", dict(containerName="Project", categoryName="Engine", sectionName="Rendering")))
    out["plugins"] = tr(lambda: c.call("PluginToolset.PluginToolset", "ListDiscoveredPlugins"))
    out["niagara"] = tr(lambda: c.call("NiagaraToolsets.NiagaraToolset_Assets", "FindNiagaraScripts", dict(folderPath="", name="", usages=["Module"], visibilities=["Library"], moduleUsageBitmask=0, bRecursive=True, bIncludeDeprecated=False)))
    return out


def main(argv):
    if not argv or argv[0] not in ("toolsets", "describe", "call", "scan"): print(__doc__ or "用法见文件开头"); return 2
    c = Client()
    if argv[0] == "scan":
        d = scan(c)
        with open(argv[1], "w", encoding="utf-8") as fh: json.dump(d, fh, ensure_ascii=False, indent=1)
        print("已写入", argv[1]); return 0
    out = c.toolsets() if argv[0] == "toolsets" else c.describe(argv[1]) if argv[0] == "describe" else c.call(argv[1], argv[2], json.loads(argv[3]) if len(argv) > 3 else {})
    print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
