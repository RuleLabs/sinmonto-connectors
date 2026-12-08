// Send sensor readings to `sinmonto eval --batch` and read one decision per
// line. Run from packages/sinmonto-cli: node examples/node/stream.mjs
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

const child = spawn("sinmonto", ["eval", "examples/policies/iot_overheat.py", "--batch"], {
  stdio: ["pipe", "pipe", "inherit"],
});

for (const celsius of [72, 85, 91, 95]) {
  const event = { entity_id: "sensor-12", fact: { type: "reading", payload: { celsius } } };
  child.stdin.write(JSON.stringify(event) + "\n");
}
child.stdin.end();

for await (const line of createInterface({ input: child.stdout })) {
  const decision = JSON.parse(line);
  const effects = decision.effects.map((e) => e.effect_type).join(", ") || "no effect";
  console.log(`${decision.entity_id} v${decision.context_version}: ${effects}`);
}

const code = await new Promise((resolve) => child.on("close", resolve));
process.exit(code);
