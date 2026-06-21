import { test } from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { createMemorydClient } from "../src/memoryd_client.js";

/**
 * Mock spawn 工厂：捕获每次 spawn 的 (bin, argv)，并返回一个可控的 fake child。
 *
 * fake child 是一个 EventEmitter，带 stdout/stderr/stdin 三个子 EventEmitter。
 * 默认行为：下一 tick 写出 stdoutData 然后 emit 'close' with exit code 0。
 * 可通过 opts 定制 stdin 的行为（如写入时 emit 'error' 模拟 EPIPE）。
 */
function makeMockSpawn(opts = {}) {
  const calls = [];
  const {
    stdoutData = "",
    exitCode = 0,
    stdinWriteThrows = false, // child.stdin.write 同步抛
    stdinEmitsError = false, // child.stdin.write 触发 'error' 事件（EPIPE）
  } = opts;

  const spawnImpl = (bin, argv, spawnOpts) => {
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();

    const stdin = new EventEmitter();
    stdin.write = (chunk) => {
      if (stdinWriteThrows) {
        throw new Error("EPIPE: synchronous write on broken pipe");
      }
      if (stdinEmitsError) {
        // 模拟内核回报 EPIPE：异步 emit 'error'
        process.nextTick(() => {
          const err = new Error("write EPIPE");
          err.code = "EPIPE";
          stdin.emit("error", err);
        });
      }
      return true;
    };
    stdin.end = () => {};
    child.stdin = stdin;

    child.kill = () => {};

    calls.push({ bin, argv, spawnOpts, child });

    // 下一 tick 输出并关闭，模拟子进程跑完
    process.nextTick(() => {
      if (stdoutData) child.stdout.emit("data", Buffer.from(stdoutData));
      process.nextTick(() => child.emit("close", exitCode));
    });

    return child;
  };

  return { spawnImpl, calls };
}

function lastArgv(calls) {
  return calls[calls.length - 1].argv;
}

// ---------------------------------------------------------------------------
// Fix #2: transcript() —— show 没有 --transcript flag，应调 ["show", memoryId]
// ---------------------------------------------------------------------------

test("transcript() builds argv ['show', <id>] with no --transcript flag", async () => {
  const { spawnImpl, calls } = makeMockSpawn({ stdoutData: "session md body" });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  const res = await client.transcript("2026-05-19-x");
  assert.equal(res.ok, true);
  const argv = lastArgv(calls);
  assert.deepEqual(argv, ["show", "2026-05-19-x"]);
  assert.equal(argv.includes("--transcript"), false);
});

// ---------------------------------------------------------------------------
// Fix #3: profile.identity() —— 应调 ["profile", "show"]，且保留 truncate
// ---------------------------------------------------------------------------

test("profile.identity() builds argv ['profile', 'show']", async () => {
  const { spawnImpl, calls } = makeMockSpawn({ stdoutData: "abble，前端独立开发者" });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  const res = await client.profile.identity({ max_chars: 300 });
  assert.equal(res.ok, true);
  const argv = lastArgv(calls);
  assert.deepEqual(argv, ["profile", "show"]);
  assert.equal(argv.includes("profile-identity"), false);
});

test("profile.identity() still truncates to max_chars", async () => {
  const { spawnImpl } = makeMockSpawn({ stdoutData: "x".repeat(800) });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  const res = await client.profile.identity({ max_chars: 100 });
  assert.equal(res.ok, true);
  assert.ok(res.data.endsWith("..."));
  assert.equal(res.data.includes("x".repeat(800)), false);
});

// ---------------------------------------------------------------------------
// Fix #4: kg.entities() —— 应调 ["kg", "entities", "--top", N, "--json"]
// ---------------------------------------------------------------------------

test("kg.entities() builds argv ['kg','entities','--top', N, ...] including --json", async () => {
  const { spawnImpl, calls } = makeMockSpawn({ stdoutData: "[]" });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  const res = await client.kg.entities({ top: 7 });
  assert.equal(res.ok, true);
  const argv = lastArgv(calls);
  assert.equal(argv[0], "kg");
  assert.equal(argv[1], "entities");
  assert.equal(argv[2], "--top");
  assert.equal(argv[3], "7");
  assert.ok(argv.includes("--json"));
  // 不应再误查 memories 表
  assert.equal(argv.includes("list"), false);
  assert.equal(argv.includes("entity"), false);
});

// ---------------------------------------------------------------------------
// Fix #5: recent() —— 应去掉无效 --type long-term，调 ["list","--limit",N,"--json"]
// ---------------------------------------------------------------------------

test("recent() builds argv ['list','--limit', N, '--json'] with no --type", async () => {
  const { spawnImpl, calls } = makeMockSpawn({ stdoutData: "[]" });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  const res = await client.recent({ limit: 5 });
  assert.equal(res.ok, true);
  const argv = lastArgv(calls);
  assert.equal(argv[0], "list");
  assert.equal(argv.includes("--type"), false);
  assert.equal(argv.includes("long-term"), false);
  assert.ok(argv.includes("--limit"));
  assert.equal(argv[argv.indexOf("--limit") + 1], "5");
  assert.ok(argv.includes("--json"));
});

// ---------------------------------------------------------------------------
// Fix #1: EPIPE-safety —— child.stdin 在写入时 emit 'error' 不应崩溃 host
// ---------------------------------------------------------------------------

test("capture() does NOT crash when child.stdin emits EPIPE on write", async () => {
  const { spawnImpl } = makeMockSpawn({
    stdoutData: "ok",
    stdinEmitsError: true,
  });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  // 不应抛/不应 unhandled 'error' 崩进程；应正常返回结构化结果
  const res = await client.capture({ content: "some captured content" });
  assert.equal(typeof res, "object");
  assert.equal(res.ok, true);
});

test("capture() returns structured result when child.stdin.write throws synchronously", async () => {
  const { spawnImpl } = makeMockSpawn({
    stdoutData: "ok",
    stdinWriteThrows: true,
  });
  const client = createMemorydClient({ mode: "cli", spawnImpl });
  // write 同步抛 EPIPE 也不应让整条链路崩——应结构化返回（不 throw）
  const res = await client.capture({ content: "some captured content" });
  assert.equal(typeof res, "object");
  assert.ok("ok" in res);
});
