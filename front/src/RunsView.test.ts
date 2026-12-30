import { describe, expect, it } from 'vitest';
import { parseFailures } from './RunsView';

describe('parseFailures', () => {
  it('列出失败的测试和原因', () => {
    const out = [
      'FAILED t.py::test_a - AssertionError: 403 != 200',
      'FAILED t.py::test_b',
      '2 failed, 22 passed in 3.1s',
    ].join('\n');
    expect(parseFailures(out)).toEqual({
      total: 24,
      items: [
        { name: 'test_a', reason: 'AssertionError: 403 != 200' },
        { name: 'test_b', reason: '' },
      ],
      loadError: null,
    });
  });

  it('脚本加载就出错时说明原因', () => {
    const out = "E   ModuleNotFoundError: No module named 'fcntl'\nERROR test_case.py\n1 error in 0.4s";
    expect(parseFailures(out).loadError).toBe("ModuleNotFoundError: No module named 'fcntl'");
  });
});
