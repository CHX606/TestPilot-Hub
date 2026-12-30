import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { Tooltip } from './Tooltip';

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

const over = (el: Element) => fireEvent(el, new MouseEvent('pointerover', { bubbles: true }));
const wait = () => act(() => void vi.advanceTimersByTime(400));

describe('悬浮提示', () => {
  it('停一会儿才出现；期间系统自带的不会冒出来；移开后原样放回', () => {
    render(<><button title="新建任务" aria-label="新建任务"><i data-testid="icon" /></button><p>别处</p><Tooltip /></>);
    const btn = screen.getByRole('button');
    over(screen.getByTestId('icon'));
    expect(screen.queryByText('新建任务')).toBeNull();
    wait();
    expect(screen.getByText('新建任务')).toHaveClass('tooltip');
    expect(btn).not.toHaveAttribute('title');
    over(screen.getByText('别处'));
    expect(screen.queryByText('新建任务')).toBeNull();
    expect(btn).toHaveAttribute('title', '新建任务');
  });

  it('一按下就收起，不挡住弹出的内容', () => {
    render(<><button title="提醒">x</button><Tooltip /></>);
    over(screen.getByRole('button'));
    wait();
    fireEvent(screen.getByRole('button'), new MouseEvent('pointerdown', { bubbles: true }));
    expect(screen.queryByText('提醒')).toBeNull();
    expect(screen.getByRole('button')).toHaveAttribute('title', '提醒');
  });

  it('显示期间内容变了，以新的为准', () => {
    const { rerender } = render(<><button title="配色：深色">x</button><p>别处</p><Tooltip /></>);
    over(screen.getByRole('button'));
    wait();
    rerender(<><button title="配色：浅色">x</button><p>别处</p><Tooltip /></>);
    over(screen.getByText('别处'));
    expect(screen.getByRole('button')).toHaveAttribute('title', '配色：浅色');
  });
});
