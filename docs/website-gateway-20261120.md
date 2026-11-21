# 2026-11-20 JoyNiu 官网入口切换

2026-11-21 更新：阿里云解析与 HTTPS 已完成，CAD 正式入口为 `https://cad.joyniu.com/`，官网为 `https://joyniu.com/`（www 同样可用）。网关接管公网80/443，域名HTTP跳转HTTPS，旧IP的HTTP入口继续保留。Let's Encrypt 证书由主机 Certbot timer 自动续期并 reload 网关。此次 CAD Web/API/egress 的容器ID、镜像、启动时间均未改变。证据位于 `/Users/neo/Desktop/JoyNiu/outputs/https-20261121/`；以下为11月20日历史切换记录。

用户授权在 122.51.168.205 同机发布 JoyNiu 公司官网，并保留现有 CAD。

- 公司官网：`http://122.51.168.205/`
- CAD：`http://122.51.168.205/cad/`
- CAD 后台保持 `/admin`，API 保持 `/api/`。
- 新 Nginx 网关在 `/opt/joyniu-gateway`，接管公网80，接入 `joyniu-cad_default`。
- 原 CAD Web 镜像不变，服务器 `.env` 中 `JOYNIU_HTTP_PORT=127.0.0.1:18080`。后续 CAD 发布务必保留该值及现有 `COMPOSE_FILE`，不要重新抢占公网80。
- API 与 egress 容器、镜像和启动时间未改变，数据库、图纸、配置凭据未迁移。
- 同IP路径兼容脚本仅注入 CAD HTML，修正根路径导航及原生返回链接，保留原浏览器origin；不读写账号或浏览器存储。
- `cad.joyniu.com` 已在网关预配为原生CAD根站点，不注入路径兼容脚本；阿里云 DNS 和 HTTPS 尚未配置。

配置备份：`/opt/joyniu-backups/website-cutover-20261120`（仅服务器受保护目录）。

官网源码及发布说明：`/Users/neo/Desktop/JoyNiu/deploy/README.md`。
发布证据：`/Users/neo/Desktop/JoyNiu/outputs/deployment-20261120/`。

公网17文件校验、官网/CAD/后台/健康接口HTTP验证通过。内置浏览器限制直接裸IP导航，页面通过SSH通道检查，CAD后台返回工作台验证通过；未重新验收付费建模或更改业务数据。
