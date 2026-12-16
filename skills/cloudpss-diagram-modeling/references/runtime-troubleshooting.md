# 实际调用异常

模块缺失时先定位失败模块与实际解释器。离线环境向部署人员报告必要缺项。可选绘图组件缺失时继续数值工作。只有诊断环境时才运行 `python -B scripts/model_pipeline.py doctor --verbose --check-capabilities`。--check-auth 只确认配置存在，实际权限由服务响应确认。

在线入口成对使用 CLOUDPSS_LOGIN_URL 和 CLOUDPSS_LOGIN_TOKEN。独立运行可使用 CLOUDPSS_API_URL、CLOUDPSS_TOKEN 或 AUTOMODELING_CONFIG 指向含 cloudpss_settings.api_url 和 token 的 YAML。严禁打印环境和凭据。401 核实登录，403 核实权限，404 核实站点和 RID。

接口缺失或参数类型不符时检查实际对象、inspect.signature、inspect.getsource 和当前安装包源码。直接使用随包库前，在同一进程调用 configure_cloudpss.configure_cloudpss() 和 sdk_bootstrap.activate()。自定义调用仍须遵守目标范围、内存和提交校验。相同输入连续失败时先取得新证据再重试。
