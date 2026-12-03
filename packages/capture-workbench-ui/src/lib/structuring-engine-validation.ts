import type { CaptureDocument } from './contracts';

export function structuringEngineIssues(engine: CaptureDocument['structuringEngine']): string[] {
  if (engine === null) return ['structuringEngine is required for structuring output'];
  const issues: string[] = [];
  if (!/^sha256:[0-9a-f]{64}$/.test(engine.digest)) {
    issues.push('structuringEngine.digest must use sha256:<64 lowercase hex>');
  }
  for (const field of ['engine', 'model', 'digest'] as const) {
    if (!engine[field].trim()) issues.push(`structuringEngine.${field} must not be empty`);
  }
  return issues;
}
