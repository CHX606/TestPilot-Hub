import { expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { BugRun } from './BugRun';

it('有问题的排前面，点开是那个 bug', () => {
  const open = vi.fn();
  render(<BugRun output={'通过 BUG-A1 双击报销两次\n复发 BUG-B2 退款不对：返回了 201\n没测成 BUG-C3 换了角色：没有这个角色'} onOpenBug={open} />);
  const rows = screen.getAllByRole('button');
  expect(rows.map((x) => x.textContent)).toEqual(['复发退款不对：返回了 201', '没测成换了角色：没有这个角色', '通过双击报销两次']);
  fireEvent.click(rows[0]);
  expect(open).toHaveBeenCalledWith('BUG-B2');
});
