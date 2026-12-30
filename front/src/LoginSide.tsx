/** 登录页左边：拿一个真实样子的问题说明这个产品做什么，比一句口号清楚。 */
export function LoginSide() {
  return (
    <aside className="login-side">
      <h2>系统和文档对不上的地方，<br />一条条找出来</h2>
      <div className="login-sample" role="img" aria-label="例子：普通成员能打开别的部门的机密文档，应该拒绝访问，实际打开了全文">
        <span className="sev-tag" data-sev="critical">严重</span>
        <p className="login-sample-title">普通成员能打开别的部门的机密文档</p>
        <div className="login-pair">
          <div className="want"><h3>应该</h3><p>拒绝访问，并留下记录</p></div>
          <div className="got"><h3>实际</h3><p>直接看到了全文</p></div>
        </div>
      </div>
    </aside>
  );
}
