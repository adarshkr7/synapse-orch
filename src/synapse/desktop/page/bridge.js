// How the page talks to the app: a call and its answer, and one stream of news.

export class Refused extends Error {}

export async function call(name, args = {}) {
  let answer;
  try {
    const got = await fetch("call", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, args }) });
    if (!got.ok) throw new Error(await got.text());
    answer = await got.json();
  } catch (problem) {
    throw new Refused(`That did not work: ${problem.message}`);
  }
  if ("refused" in answer) throw new Refused(answer.refused);
  return answer.value;
}

export function listen(run) {
  const stream = new EventSource("stream"); // connects again by itself, and then gets everything anew
  stream.onmessage = (event) => run(JSON.parse(event.data));
}
