/* eslint-disable @typescript-eslint/no-require-imports -- pm2 配置必须使用 CommonJS */
const path = require('node:path')

const ROOT = __dirname

/**
 * pm2 常驻配置：web(8080) / api(3600) / stockframe(8770)。
 * 通过 `pnpm pm2:start` 启动，脚本会先构建 contracts 再拉起本配置。
 */
module.exports = {
  apps: [
    {
      name: 'hive-vision-web',
      script: path.join(ROOT, 'node_modules/vite/bin/vite.js'),
      args: '--port 8080 --strictPort',
      cwd: ROOT,
      env: { NODE_ENV: 'development' },
      autorestart: true,
      time: true,
    },
    {
      name: 'hive-vision-api',
      // 直接用 node 加载 tsx，避免 tsx CLI 再 fork 一个子进程（Windows 下会弹出无法关闭的 node.exe 控制台窗口）
      script: path.join(ROOT, 'server/src/index.ts'),
      interpreter: 'node',
      interpreter_args: '--import tsx',
      cwd: path.join(ROOT, 'server'),
      env: {
        NODE_ENV: 'development',
        PORT: '3600',
        HOST: '127.0.0.1',
        // pm2 不继承 shell 环境，令牌需要显式透传；留空时回环地址仍可用
        WRITE_TOKEN: process.env.WRITE_TOKEN || '',
      },
      autorestart: true,
      time: true,
    },
    {
      name: 'hive-vision-stockframe',
      script: path.join(ROOT, 'tools/stockframe/tools/service/start.pyw'),
      interpreter: 'python',
      cwd: ROOT,
      // pm2 若从 IDE 终端启动，会继承 IDE 注入的 HTTP(S)_PROXY（如 127.0.0.1:52920）；
      // 该代理随 IDE 会话退出后，Python 取数会稳定报 WinError 10061 / 502。
      // 引擎直连东财等站点，这里显式清空代理，避免受宿主环境影响。
      env: {
        HTTP_PROXY: '',
        HTTPS_PROXY: '',
        http_proxy: '',
        https_proxy: '',
        ALL_PROXY: '',
        all_proxy: '',
      },
      // start.pyw 在端口已被占用时以 0 退出，交给 pm2 视为正常结束而不是反复重启
      stop_exit_codes: [0],
      autorestart: true,
      time: true,
    },
  ],
}
