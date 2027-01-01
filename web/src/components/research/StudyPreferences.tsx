import { useEffect, useState } from "react";
import { Pin, PinOff } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { readShortcut, saveShortcut, useGuidePreference } from "@/lib/study-preferences";

export function GuideSettings() {
  const { tl } = useT();
  const guide = useGuidePreference();
  const [cleared, setCleared] = useState<boolean>();
  return (
    <div className="space-y-2 border-t pt-3 text-sm">
      <label className="flex min-h-10 items-center gap-2">
        <input type="checkbox" className="size-4 accent-primary" checked={!guide.hidden} onChange={(e) => guide.change(!e.target.checked)} />
        {tl({ zh: "在首页显示入门引导", en: "Show getting started on Home" })}
      </label>
      <p className="max-w-prose text-muted-foreground">{tl({
        zh: "首页只在此浏览器保留最近打开及置顶的课题编号和引导偏好。清除快捷入口不影响研究数据。",
        en: "Home remembers only the last and pinned topic IDs and guide preference in this browser. Removing shortcuts keeps your research data.",
      })}</p>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" className="min-h-11 sm:min-h-9" onClick={() => {
          const pinned = saveShortcut("pinned", null);
          const recent = saveShortcut("recent", null);
          setCleared(pinned && recent);
        }}>{tl({ zh: "清除首页课题快捷入口", en: "Clear Home topic shortcuts" })}</Button>
        <Link className="inline-flex min-h-11 items-center text-primary underline sm:min-h-9" to="/research/starter">
          {tl({ zh: "重新打开入门练习", en: "Reopen getting started" })}
        </Link>
      </div>
      {cleared && <p role="status">{tl({ zh: "已清除首页课题快捷入口。", en: "Home topic shortcuts cleared." })}</p>}
      {(!guide.saved || cleared === false) && <p role="status">{tl({ zh: "浏览器无法保存此偏好，研究记录未变。", en: "This preference could not be saved. Research records are unchanged." })}</p>}
    </div>
  );
}

export function TopicPin({ id }: { id: string }) {
  const { tl } = useT();
  const [pinned, setPinned] = useState(() => readShortcut("pinned") === id);
  const [error, setError] = useState(false);
  useEffect(() => { saveShortcut("recent", id); }, [id]);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button variant="outline" type="button" size="sm" className="min-h-11 sm:min-h-8" aria-pressed={pinned}
        onClick={() => {
          const saved = saveShortcut("pinned", pinned ? null : id);
          if (saved) setPinned(!pinned);
          setError(!saved);
        }}>
        {pinned ? <PinOff className="size-4" aria-hidden /> : <Pin className="size-4" aria-hidden />}
        {pinned ? tl({ zh: "取消置顶", en: "Unpin from Home" }) : tl({ zh: "置顶到首页", en: "Pin to Home" })}
      </Button>
      {error && <span role="status" className="text-xs text-warning">{tl({ zh: "此浏览器无法保存置顶。", en: "Pinning is unavailable in this browser." })}</span>}
    </div>
  );
}

export function HandoffHelp() {
  const { tl } = useT();
  return (
    <details className="text-sm">
      <summary className="min-h-11 cursor-pointer py-2 text-primary sm:min-h-8">
        {tl({ zh: "怎样让外部助手接手？", en: "How do I hand off to an external agent?" })}
      </summary>
      <ol className="max-w-prose list-decimal space-y-2 pb-3 pl-5 leading-relaxed">
        <li>{tl({
          zh: "助手是可选的。桌面管理台展开「外部助手」，选择客户端。只查阅时使用只读权限，修改或运行需要对应授权。",
          en: "Agents are optional. In the desktop manager, expand External agent and choose a client. Start with read-only access. Editing or running requires separate scopes.",
        })}</li>
        <li>{tl({
          zh: "按客户端说明接入并验连，再在客户端核实当前实例和权限。复制交接指令只写入剪贴板，不会发送消息，也不会复制凭据或研究正文。",
          en: "Connect and verify the client, then check the instance and scopes. Copying a handoff only puts a topic command on the clipboard. It sends nothing and excludes credentials and research text.",
        })}</li>
        <li>{tl({
          zh: "在已授权的客户端粘贴指令。助手可按权限读取课题内容。先核对目标版本，再跟踪原任务和运行。停止使用时，在管理台解除接入或断开本机连接。服务端部署请让管理者撤销该客户端凭据。",
          en: "Paste into the authorized client. It can read topic content within its scopes. Verify the goal version and follow the original job. To disconnect, detach in the manager or ask a server operator to revoke the client credential.",
        })}</li>
        <li>{tl({
          zh: "工作摘要和助手解释是待复核的记录。以系统产物核对数值，正式结论见研究文档。",
          en: "Working notes and agent interpretations need review. Verify figures against system artifacts and consult research documents for formal conclusions.",
        })} <Link className="text-primary underline" to="/research/docs">{tl({ zh: "查看正式文档", en: "Read research documents" })}</Link></li>
      </ol>
    </details>
  );
}
