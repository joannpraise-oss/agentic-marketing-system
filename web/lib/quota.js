// The Create tab's "images left" line. The backend enforces the quota; this only explains it.

/** Images a run makes: one per angle, or 3 with none (schemas/creative.py creative_count). */
export const runSize = (angles) => (angles.length ? angles.length : 3);

/** { text, canRun } for a run of `count` images, given /me's used and limit. */
export function quotaLine(used, limit, count) {
  const left = Math.max(0, limit - used);
  const images = (n) => `${n} free image${n === 1 ? "" : "s"}`;
  if (left === 0) return { text: "You’ve used your free images.", canRun: false };
  if (count > left) return { text: `You have ${images(left)} left. Pick fewer angles.`, canRun: false };
  const pool = used === 0 ? images(limit) : `${images(left)} left`;
  return { text: `This uses ${count} of your ${pool}.`, canRun: true };
}
