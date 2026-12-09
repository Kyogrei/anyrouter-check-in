# Oracle 定时兜底

`checkin-trigger.timer` 每 15 分钟检查正式签到工作流的公开运行结果。
超过 6 小时没有成功记录时补跑；最近一次失败则等 1 小时后重试。
已有排队或运行中的任务时等待，超过 90 分钟仍未结束则明确报错。
GitHub API、Git 推送或数据校验失败也会报错，并在下一轮重新检查。

服务器通过仅绑定本仓库的 SSH Deploy Key 向 `oracle-checkin-trigger` 分支提交
`.checkin-trigger/heartbeat.json`。`oracle-relay.yml` 在分支推送后使用临时
`GITHUB_TOKEN` 启动 `main` 上的正式工作流，运行标题为 **Oracle 兜底签到**。
正式签到继续使用 `production` Secrets；服务器不保存站点密码或个人 GitHub Token。
中继接受请求后，兜底程序仍需等正式工作流成功，才将结果标记为健康。

## 服务端文件

- `/opt/checkin-trigger/oracle_trigger.py`：root 所有的只读程序。
- `/var/lib/checkin-trigger/id_ed25519`：专用用户持有的仓库密钥，权限 600。
- `/var/lib/checkin-trigger/known_hosts`：由 GitHub 官方 Meta API 核对的主机公钥。
- `/var/lib/checkin-trigger/state.json`：最近检查、触发和正式签到确认记录。
- `/etc/systemd/system/checkin-trigger.service` 和 `.timer`：使用专用非登录用户、开机自启、错过后补查。

初次部署需先将本仓库的当前 `main` 建为 `oracle-checkin-trigger` 分支，并为服务器公钥
创建本仓库的可写 Deploy Key。程序只向这个专用分支提交触发标记。
将程序和单元文件安装到上述位置后，运行：

```sh
sudo systemd-analyze verify /etc/systemd/system/checkin-trigger.service /etc/systemd/system/checkin-trigger.timer
sudo systemctl daemon-reload
sudo systemctl enable --now checkin-trigger.timer
```

## 核查

```sh
systemctl list-timers checkin-trigger.timer
sudo journalctl -u checkin-trigger.service -n 20 --no-pager
sudo cat /var/lib/checkin-trigger/state.json
```

`requested` 仅表示已推送触发标记；`healthy` 表示正式工作流近期成功。
`failed` 或 `error` 会让服务退出失败，具体原因写入日志与状态文件。
首次安装验证可在服务停止时将状态文件的 `force_next` 设为 `true`，仅强制请求一次；
该标志在推送成功后自动清除。之后确认 **Oracle 兜底签到** 的三个作业全部通过，
并再次检查服务能识别成功记录、跳过重复签到。

## 停用

```sh
sudo systemctl disable --now checkin-trigger.timer
```

撤销仓库 Settings → Deploy keys 中的专用 Oracle 密钥可立即撤销服务器写入权限。
此兜底处理 GitHub 定时事件漏发；GitHub 整体不可用时会记录失败并继续重试。
