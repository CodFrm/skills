import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import type { AgentToolResult } from "@earendil-works/pi-agent-core";
import type { Message } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { OnUpdate, ResolvedTaskRequest, SubagentParams, TaskResult, UsageStats } from "./types.ts";
import { ensureResumableSession, newSubagentSessionId } from "./session.ts";
import { validateTaskRequest } from "./validation.ts";

export const SUBAGENT_CHILD_ENV = "DEV_KIT_PI_SUBAGENT_CHILD";

export async function executeSubagent(
	params: SubagentParams,
	pi: ExtensionAPI,
	signal: AbortSignal | undefined,
	onUpdate: OnUpdate | undefined,
	ctx: ExtensionContext,
): Promise<AgentToolResult<TaskResult>> {
	const validation = validateTaskRequest(params, pi, ctx);
	if (!validation.ok) throw new Error(`Invalid subagent request: ${validation.error}`);

	const result = await runSingleTask(validation.request, ctx, signal, onUpdate);
	return isFailedResult(result)
		? { content: [{ type: "text", text: formatFailure(result) }], details: result, isError: true }
		: { content: [{ type: "text", text: getFinalOutput(result.messages) || "(no output)" }], details: result };
}

export async function runSingleTask(
	request: ResolvedTaskRequest,
	ctx: ExtensionContext,
	signal: AbortSignal | undefined,
	onUpdate: OnUpdate | undefined,
): Promise<TaskResult> {
	const sessionId = request.resume ? undefined : newSubagentSessionId();
	const result = createResult(request, sessionId);
	if (signal?.aborted) {
		markAborted(result);
		return result;
	}

	const args = ["--mode", "json", "-p"];
	// 子会话一律落盘：失败、被上游错误打断或被杀掉之后，父会话能 `pi --session <path>` 接着跑，
	// 不用从零重派。resume 时续跑指定会话，否则新开一个带固定 id 的会话。
	if (request.resume) {
		args.push("--session", request.resume);
	} else {
		args.push("--session-id", sessionId!, "--name", sessionName(request));
	}
	if (request.model) args.push("--model", request.model);
	if (request.thinking) args.push("--thinking", request.thinking);
	args.push("--tools", request.tools.join(","));
	args.push(isTrustedChild(ctx, request.cwd) ? "--approve" : "--no-approve");

	const promptDir = fs.mkdtempSync(path.join(os.tmpdir(), "dev-kit-subagent-"));
	if (request.profile === "general" && request.tools.length > 0) {
		const verifierPath = path.join(promptDir, "general-tool-verifier.mjs");
		fs.writeFileSync(verifierPath, generalToolVerifierSource(request.tools), { encoding: "utf8", mode: 0o600 });
		args.push("--extension", verifierPath);
	}
	const promptPath = path.join(promptDir, "system-prompt.md");
	fs.writeFileSync(promptPath, systemPrompt(request.profile), { encoding: "utf8", mode: 0o600 });
	args.push("--append-system-prompt", promptPath, `Task: ${request.task}`);

	try {
		result.exitCode = await spawnAndCollect(args, request.cwd, result, signal, onUpdate);
		finalizeFailureEvidence(result);
		return result;
	} finally {
		// 无论成败都留一份可 resume 的 session，失败时 formatFailure 会把路径和续跑命令告诉父会话。
		const resolvedId = sessionId ?? resumeSessionId(request);
		result.sessionId = resolvedId;
		result.sessionPath = ensureResumableSession({
			cwd: request.cwd,
			id: resolvedId,
			messages: result.messages,
			preferredPath: request.resumePath,
		});
		fs.rmSync(promptDir, { recursive: true, force: true });
	}
}

function spawnAndCollect(
	args: string[],
	cwd: string,
	result: TaskResult,
	signal: AbortSignal | undefined,
	onUpdate: OnUpdate | undefined,
): Promise<number> {
	return new Promise(resolve => {
		const invocation = getPiInvocation(args);
		let proc;
		try {
			proc = spawn(invocation.command, invocation.args, {
				cwd,
				env: { ...process.env, [SUBAGENT_CHILD_ENV]: "1" },
				shell: false,
				stdio: ["ignore", "pipe", "pipe"],
			});
		} catch (error) {
			result.errorMessage = error instanceof Error ? error.message : String(error);
			resolve(1);
			return;
		}

		let buffer = "";
		let settled = false;
		let wasAborted = false;
		let forceTimer: ReturnType<typeof setTimeout> | undefined;

		const finish = (code: number) => {
			if (settled) return;
			settled = true;
			if (forceTimer) clearTimeout(forceTimer);
			signal?.removeEventListener("abort", abortChild);
			if (wasAborted) markAborted(result);
			resolve(code);
		};

		const abortChild = () => {
			if (settled || wasAborted) return;
			wasAborted = true;
			proc.kill("SIGTERM");
			forceTimer = setTimeout(() => {
				if (!settled) proc.kill("SIGKILL");
			}, 5000);
			forceTimer.unref?.();
		};

		const processLine = (line: string) => {
			if (!line.trim()) return;
			let event: { type?: string; message?: Message };
			try {
				event = JSON.parse(line);
			} catch {
				return;
			}
			if ((event.type === "message_end" || event.type === "tool_result_end") && event.message) {
				result.messages.push(event.message);
				if (event.type === "message_end" && event.message.role === "assistant") {
					result.usage.turns += 1;
					const usage = event.message.usage;
					if (usage) {
						result.usage.input += usage.input || 0;
						result.usage.output += usage.output || 0;
						result.usage.cacheRead += usage.cacheRead || 0;
						result.usage.cacheWrite += usage.cacheWrite || 0;
						result.usage.cost += usage.cost?.total || 0;
						result.usage.contextTokens = usage.totalTokens || 0;
					}
					if (event.message.model) result.model = event.message.model;
					if (event.message.stopReason) result.stopReason = event.message.stopReason;
					if (event.message.errorMessage) {
						result.errorMessage = event.message.errorMessage;
					} else if (event.message.stopReason === "stop") {
						// A later turn that stopped cleanly resolves an earlier transient
						// stream error (e.g. "Stream ended without finish_reason").
						result.errorMessage = undefined;
					}
				}
				onUpdate?.({
					content: [{ type: "text", text: getFinalOutput(result.messages) || "(running...)" }],
					details: result,
				});
			}
		};

		// Decode as streams so a multi-byte character split across chunks is joined, not replaced.
		proc.stdout.setEncoding("utf8");
		proc.stderr.setEncoding("utf8");
		proc.stdout.on("data", data => {
			buffer += data;
			const lines = buffer.split("\n");
			buffer = lines.pop() || "";
			for (const line of lines) processLine(line);
		});
		proc.stderr.on("data", data => {
			result.stderr += data;
		});
		proc.on("close", (code, terminationSignal) => {
			if (buffer.trim()) processLine(buffer);
			if (code === null && terminationSignal && !wasAborted) {
				result.stopReason = "error";
				result.errorMessage ||= `Subagent terminated by ${terminationSignal}`;
				finish(1);
				return;
			}
			finish(code ?? 1);
		});
		proc.on("error", error => {
			result.errorMessage = error.message;
			finish(1);
		});

		if (signal?.aborted) abortChild();
		else signal?.addEventListener("abort", abortChild, { once: true });
	});
}

function getPiInvocation(args: string[]): { command: string; args: string[] } {
	const currentScript = process.argv[1];
	const isBunVirtualScript = currentScript?.startsWith("/$bunfs/root/");
	if (currentScript && !isBunVirtualScript && fs.existsSync(currentScript)) {
		return { command: process.execPath, args: [currentScript, ...args] };
	}
	const execName = path.basename(process.execPath).toLowerCase();
	return /^(node|bun)(\.exe)?$/.test(execName)
		? { command: "pi", args }
		: { command: process.execPath, args };
}

function isTrustedChild(ctx: ExtensionContext, cwd: string): boolean {
	if (!ctx.isProjectTrusted()) return false;
	const parent = fs.realpathSync(ctx.cwd);
	const relative = path.relative(parent, cwd);
	return relative === "" || (!relative.startsWith(`..${path.sep}`) && relative !== ".." && !path.isAbsolute(relative));
}

function systemPrompt(profile: ResolvedTaskRequest["profile"]): string {
	const lines = [
		"You are a dispatched subagent. Execute only the assigned task; when using-dev-kit is loaded, obey its SUBAGENT-STOP.",
		"Do not ask the user. You must not invoke or delegate to subagent. You must not take over the whole plan. Follow the requested return format exactly.",
		`Permission profile: ${profile}.`,
	];
	if (profile === "read-only") {
		lines.push(
			"You must not produce side effects or modify files.",
			"Use bash only for read-only inspection such as git diff, git show, and git log.",
		);
	}
	return lines.join("\n");
}

function generalToolVerifierSource(requestedTools: string[]): string {
	return [
		`const requestedTools = ${JSON.stringify(requestedTools)};`,
		"export default function generalToolVerifier(pi) {",
		"\tpi.on(\"input\", () => {",
		"\t\tconst activeTools = new Set(pi.getActiveTools());",
		"\t\tconst missingTools = requestedTools.filter(tool => !activeTools.has(tool));",
		"\t\tif (missingTools.length === 0) return;",
		"\t\tprocess.stderr.write(`Pi subagent diagnostic: requested general tool(s) ${missingTools.join(\", \")} were not activated in the child Pi process; task was not executed.\\n`);",
		"\t\tprocess.exitCode = 1;",
		"\t\treturn { action: \"handled\" };",
		"\t});",
		"}",
	].join("\n");
}

function createResult(request: ResolvedTaskRequest, sessionId: string | undefined): TaskResult {
	return {
		task: request.task,
		profile: request.profile,
		cwd: request.cwd,
		exitCode: -1,
		messages: [],
		stderr: "",
		usage: emptyUsage(),
		model: request.model,
		sessionId,
	};
}

/** 续跑时 session id 未知；从路径或 id 里取回一个用于回传和找回文件。 */
function resumeSessionId(request: ResolvedTaskRequest): string {
	if (request.resumePath) return path.basename(request.resumePath, ".jsonl").replace(/^[^_]*_/, "");
	return request.resume ?? "unknown";
}

/** session 列表里的显示名：看得出是哪个 profile 派发、任务开头是什么。 */
function sessionName(request: ResolvedTaskRequest): string {
	const firstLine = request.task.split("\n")[0].replace(/\s+/g, " ").trim().slice(0, 60);
	return `subagent/${request.profile}: ${firstLine}`;
}

function markAborted(result: TaskResult): void {
	if (result.exitCode <= 0) result.exitCode = 1;
	result.stopReason = "aborted";
	result.errorMessage = "Subagent was aborted";
}

function finalizeFailureEvidence(result: TaskResult): void {
	if (result.stopReason === "aborted") return;
	const upstream = upstreamErrorAnswer(result.messages);
	if (upstream) {
		// 上游把 404 之类的错误当成一次正常回答返回时，子进程 exit 0、stopReason stop；
		// 照成功返回会让父会话把错误串当结论。判失败并留 resume 证据。
		result.stopReason = "error";
		result.errorMessage = `Upstream returned an error as the answer: ${upstream}`;
		return;
	}
	if (result.exitCode === 0 && result.stopReason !== "error") return;
	result.stopReason = "error";
	result.errorMessage ||= result.exitCode === 0
		? "Subagent reported an error"
		: `Subagent exited with code ${result.exitCode}`;
}

/** 只认 `⚠ NOT_FOUND (code 404): ...` 这类上游错误串，长度也限住，避免误判真实短回答。 */
const UPSTREAM_ERROR_ANSWER = /^⚠\s*\S[^\n]{0,120}?\(code \d{3}\)/;

function upstreamErrorAnswer(messages: Message[]): string | undefined {
	for (let index = messages.length - 1; index >= 0; index -= 1) {
		const message = messages[index];
		if (message.role !== "assistant") continue;
		if (message.content.some(part => part.type === "toolCall")) return undefined;
		const text = message.content
			.filter(part => part.type === "text")
			.map(part => part.text)
			.join("")
			.trim();
		if (!text || text.length > 200) return undefined;
		return UPSTREAM_ERROR_ANSWER.test(text) ? text : undefined;
	}
	return undefined;
}

export function getFinalOutput(messages: Message[]): string {
	for (let index = messages.length - 1; index >= 0; index -= 1) {
		const message = messages[index];
		if (message.role !== "assistant") continue;
		for (let partIndex = message.content.length - 1; partIndex >= 0; partIndex -= 1) {
			const part = message.content[partIndex];
			if (part.type === "text") return part.text;
		}
	}
	return "";
}

export function isFailedResult(result: TaskResult): boolean {
	return result.exitCode !== 0 || result.stopReason === "error" || result.stopReason === "aborted";
}

export function formatFailure(result: TaskResult): string {
	const lines = ["Subagent failed.", `Exit code: ${result.exitCode}`];
	if (result.stopReason) lines.push(`Stop reason: ${result.stopReason}`);
	if (result.errorMessage) lines.push(`Error: ${result.errorMessage}`);
	if (result.stderr.trim()) lines.push(`Stderr: ${result.stderr.trim()}`);
	const output = getFinalOutput(result.messages);
	if (output) lines.push(`Last output: ${output}`);
	if (result.sessionPath) {
		lines.push(`Session: ${result.sessionPath}`);
		lines.push(`Resume: pi --session ${result.sessionPath}`);
	}
	return lines.join("\n");
}

function emptyUsage(): UsageStats {
	return { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0, contextTokens: 0, turns: 0 };
}
