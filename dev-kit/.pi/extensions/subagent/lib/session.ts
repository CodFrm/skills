import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import type { Message } from "@earendil-works/pi-ai";

/** Pi 的 session 文件版本；重建出来的文件要能被 `pi --session <path>` 直接打开。 */
const SESSION_VERSION = 3;

/** 每次派发一个稳定、可读的 session id：字母数字加 `-`，满足 `--session-id` 的字符要求。 */
export function newSubagentSessionId(): string {
	return `subagent-${randomUUID().replace(/-/g, "").slice(0, 12)}`;
}

/** 与 pi 相同的 session 根目录优先级：`PI_CODING_AGENT_SESSION_DIR` → `<agent dir>/sessions`。 */
export function sessionRoot(): string {
	const explicit = process.env.PI_CODING_AGENT_SESSION_DIR?.trim();
	if (explicit) return path.resolve(explicit);
	const agentDir = process.env.PI_CODING_AGENT_DIR?.trim() || path.join(os.homedir(), ".pi", "agent");
	return path.join(path.resolve(agentDir), "sessions");
}

/** pi 按工作目录分目录存 session：`--<cwd 去掉分隔符并把 / \ : 换成 ->--`。 */
export function sessionDirFor(cwd: string): string {
	const encoded = cwd.replace(/^[/\\]+/, "").replace(/[/\\:]/g, "-");
	return path.join(sessionRoot(), `--${encoded}--`);
}

/** 按 id 在全部 session 目录里找已落盘的文件；子进程自己写过就直接用它。 */
export function findSessionFile(id: string): string | undefined {
	const root = sessionRoot();
	if (!fs.existsSync(root)) return undefined;
	for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
		if (!entry.isDirectory()) continue;
		const dir = path.join(root, entry.name);
		let names: string[];
		try {
			names = fs.readdirSync(dir);
		} catch {
			continue;
		}
		const match = names.find(name => name.endsWith(`_${id}.jsonl`));
		if (match) return path.join(dir, match);
	}
	return undefined;
}

/**
 * 保证这次运行留下一个可 resume 的 session 文件，返回它的绝对路径。
 * 子进程自己写过（正常情况）就直接返回；它没写成（启动失败、被 SIGKILL、伪造的子进程）时
 * 用已收集到的消息重建一份，父会话因此总能 `pi --session <path>` 接着跑。
 */
export function ensureResumableSession(options: {
	cwd: string;
	id: string;
	messages: Message[];
	/** 续跑时调用方给的 session 文件；它本身就是可 resume 的那份。 */
	preferredPath?: string;
}): string | undefined {
	if (options.preferredPath && fs.existsSync(options.preferredPath)) return options.preferredPath;
	const existing = findSessionFile(options.id);
	if (existing) return existing;
	if (options.messages.length === 0) return undefined;
	const file = path.join(sessionDirFor(options.cwd), `${timestampSlug()}_${options.id}.jsonl`);
	try {
		writeSessionFile(file, options.id, options.cwd, options.messages);
		return file;
	} catch {
		return undefined;
	}
}

/** 把收集到的消息写成 pi session 文件：头部 + 一条线性的 message 链。 */
export function writeSessionFile(file: string, id: string, cwd: string, messages: Message[]): void {
	const lines = [JSON.stringify({
		type: "session",
		version: SESSION_VERSION,
		id,
		timestamp: new Date().toISOString(),
		cwd,
	})];
	let parentId: string | null = null;
	messages.forEach((message, index) => {
		const entryId = index.toString(16).padStart(8, "0");
		const timestamp = message.timestamp ?? Date.now();
		lines.push(JSON.stringify({
			type: "message",
			id: entryId,
			parentId,
			timestamp: new Date(timestamp).toISOString(),
			message,
		}));
		parentId = entryId;
	});
	fs.mkdirSync(path.dirname(file), { recursive: true });
	fs.writeFileSync(file, `${lines.join("\n")}\n`, { encoding: "utf8", mode: 0o600 });
}

function timestampSlug(): string {
	return new Date().toISOString().replace(/[:.]/g, "-");
}
