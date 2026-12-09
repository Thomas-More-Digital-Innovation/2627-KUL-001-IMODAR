const browsers: [RegExp, string][] = [
  [/Edg\//, 'Edge'],
  [/OPR\//, 'Opera'],
  [/Firefox\//, 'Firefox'],
  [/Chrome\//, 'Chrome'],
  [/Safari\//, 'Safari'],
];
// Order matters: Android and ChromeOS agents also mention Linux, iOS agents mention Mac OS X.
const systems: [RegExp, string][] = [
  [/Windows/, 'Windows'],
  [/Android/, 'Android'],
  [/iPhone|iPad/, 'iOS'],
  [/CrOS/, 'ChromeOS'],
  [/Mac OS X/, 'macOS'],
  [/Linux/, 'Linux'],
];

const find = (agent: string, rules: [RegExp, string][]) =>
  rules.find(([pattern]) => pattern.test(agent))?.[1];

/** A readable name such as "Chrome on Windows" for a user-agent string. */
export function describeDevice(agent: string | null): string {
  const browser = agent && find(agent, browsers);
  const system = agent && find(agent, systems);
  if (browser && system) return `${browser} on ${system}`;
  return browser || system || 'Unknown device';
}
