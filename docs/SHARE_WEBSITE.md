# 将上海漫游分享给其他电脑和手机

本机支持ngrok固定开发域名，以及localhost.run临时域名。公网请求经过只开放访客功能的8002端口网关，再调用现有8001端口Agent。Dify继续在本机运行。

## 固定网址和重启后恢复

当前Windows账号已配置名为 `ShanghaiGuide AutoStart.lnk` 的登录启动项。登录Windows后，本机ngrok已授权时，后台程序先启动网站和固定隧道，再并行加载助手。Dify尚未启动或助手加载期间，页面显示等待提示并定时重试。它不会替用户启动Docker、修改Dify模型配置或要求登录Dify管理页面。Dify API能正常提供服务即可。

只需首次完成以下账号准备。注册并登录 https://dashboard.ngrok.com/signup ，在控制台找到Your Authtoken。双击项目目录 `ConfigureNgrok.bat`，在本机终端粘贴Token，输入会隐藏。Token存入Git忽略的 `.cache/public/ngrok.yml`，不发到聊天、不写入代码。自动程序会在授权后启动，地址写入 `Website-Address.txt`。

ngrok免费账号分配的开发域名与账号绑定，重启客户端后仍可使用。免费版有用量限制，初次浏览可能出现服务提示页，需要点击Visit。详见 [ngrok官方免费计划说明](https://ngrok.com/docs/pricing-limits/free-plan-limits)。

Windows启动项通过当前用户的Startup目录注册，免管理员权限和Windows密码。日志为 `.cache/public/auto-share.log`。只有登录Windows后自动恢复，开机停留在登录界面时不会运行。已实际模拟停止全部网站进程并通过该启动项恢复，域名保持不变。还验证了网关异常退出后自动恢复，尚未进行真实整机重启验收。

ngrok子进程使用独立环境，清除启动器继承的HTTP_PROXY、HTTPS_PROXY等代理变量，避免免费账号触发ERR_NGROK_9009。该处理不修改系统环境，也不影响模型客户端或其他程序。若当前网络无法直接连接ngrok，仍可能无法上线，需要排查网络。

分享程序每15秒检查本地Agent和网关，异常退出后尝试拉起。程序或Windows重启会丢失内存中的对话上下文，固定域名仍保持。

双击 `StopSharing.bat` 会抑制本次Windows会话内的自动重启。需要恢复时手动运行 `ShareWebsite.bat`，或下次登录Windows。移除自动恢复时可删除Windows启动目录中的 `ShanghaiGuide AutoStart.lnk`，保留项目和Dify即可。

## 日常使用

1. 保持电脑联网，启动Docker和Dify。
2. 双击项目目录中的 `ShareWebsite.bat`。已有Agent服务会被复用，否则程序自动启动。
3. 等待出现 `PUBLIC WEBSITE`。打开同目录 `Website-Address.txt`，复制里面的网址发给别人。
4. 保持分享程序运行。其他人可直接用电脑或手机浏览器打开该网址。
5. 需要关闭公网入口时双击 `StopSharing.bat`。Dify继续运行，启动分享前就存在的Agent也会保留。

分享程序可在后台运行，仍可通过 `StopSharing.bat` 关闭。无需同时再开一个分享程序，重复运行会提示已启动。未配置ngrok时手动启动会使用临时域名，自动登录启动只接受已授权的ngrok固定入口。

## 地址和可用性

免费隧道共享带宽，可能限速、断线或定期更换域名。程序会自动重连，并更新 `Website-Address.txt`。该地址适合临时课程演示，不能承诺永久有效。电脑休眠、断网或关闭后网站将不可用。本程序不修改Windows电源设置或开机自启。

规则来自 [localhost.run基础说明](https://localhost.run/docs) 和 [免费服务说明](https://localhost.run/docs/free-tier)。

## 已实现的访问保护

- 公网只开放首页、两份静态资源、必要的状态检查和访客流式问答。
- `/docs`、`/openapi.json`、开发版问答、来源与诊断记录不对公网开放。
- 网关强制使用reader模式，剔除内部指标、计划、案例和来源事件。模型密钥仅在本机后端使用。
- 访客Cookie使用随机标识，并在后端重新生成用户身份。同名session也不会让不同访客共享对话。
- 默认最多4个同时处理的请求，每个访客每小时30次、整个分享入口每小时200次。超出时返回429，页面提示稍后重试。
- 计数保存在内存，重启后清零。更换Cookie可绕过单访客限制，但不能绕过当前进程的全局限制。
- 隧道会终止HTTPS，因此运营方会经手网页和对话流量。不要在演示中输入个人敏感信息。

## 验证与排查

自动化网关测试为 `python -m pytest tests/test_public_web.py -q`。

公网真实问答检查为 `python scripts/verify_public_site.py`，会调用现有模型和Dify，使用当前最新地址并保存 `reports/PUBLIC_WEBSITE_SMOKE.json`。该脚本包含中文、英文、多轮追问及域外拒答检查。

本机运行日志保存在 `.cache/public/`。`share.out.log`记录公网地址，`share.err.log`记录启动错误，`public_web.log`记录网关启动状态，`tunnel.log`记录穿透连接与免费服务限速提示。上述缓存、实际公网地址、密钥均不会提交到Git。
