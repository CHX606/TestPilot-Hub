import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { KnowledgeDocs } from './KnowledgeDocs';
import { KnowledgeView } from './KnowledgeView';
import { NewSuiteForm } from './SuitesView';
import { TeamView } from './TeamView';
import type { ExperienceNote } from './types';

const uploads: Array<Record<string, unknown>> = [];
const open = (items: unknown[], name = 'a.yaml') => {
  uploads.length = 0;
  vi.stubGlobal('fetch', vi.fn(async (u: RequestInfo | URL, init?: RequestInit) => {
    if (String(u).endsWith('/upload')) uploads.push(JSON.parse(String(init?.body)));
    return new Response(JSON.stringify(String(u).endsWith('/upload') ? { filename: 'a.yaml', chunks: 3 } : { items }), { status: 200 });
  }));
  const { container } = render(<KnowledgeDocs canEdit notify={vi.fn()} />);
  return async () => {
    await screen.findByLabelText('上传接口文档');
    fireEvent.change(container.querySelector('input[type=file]')!, { target: { files: [Object.assign(new File(['x'], name), { text: async () => 'x' })] } });
  };
};

describe('知识库资料', () => {
  beforeEach(() => vi.unstubAllGlobals());

  it('已有资料时先问，不会默认清空', async () => {
    const pick = open([{ filename: '旧的.md', doc_type: 'prd', chunks: 9 }]);
    await pick();
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('原来的 1 份资料怎么办');
    expect(uploads).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: '保留，加进去' }));
    await waitFor(() => expect(uploads).toMatchObject([{ filename: 'a.yaml', replace_existing: false }]));
  });

  it('选了清掉才清掉', async () => {
    await open([{ filename: '旧的.md', doc_type: 'prd', chunks: 9 }])();
    fireEvent.click(await screen.findByRole('button', { name: '全部清掉，只留这份' }));
    await waitFor(() => expect(uploads).toMatchObject([{ replace_existing: true }]));
  });

  it('没有资料时不多问一句；.md 自动当需求文档', async () => {
    await open([], '需求.md')();
    await waitFor(() => expect(uploads).toMatchObject([{ kind: 'prd', replace_existing: false }]));
  });
});

describe('生成新套件', () => {
  it('没写需求不能生成；没起名字时用需求的第一句', () => {
    const onCreate = vi.fn();
    render(<NewSuiteForm busy={false} onCancel={vi.fn()} onCreate={onCreate} />);
    expect(screen.getByRole('button', { name: '生成' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('要测什么'), { target: { value: '退款不能超过实付。超过时返回 422' } });
    fireEvent.click(screen.getByRole('button', { name: '生成' }));
    expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ title: '退款不能超过实付', requirement: '退款不能超过实付。超过时返回 422' }));
  });
});

describe('知识库页面', () => {
  it('没有资料时不摆搜索框，三种资料各有上传；有资料才能搜', async () => {
    open([]);
    cleanup();
    const { unmount } = render(<KnowledgeView canEdit notify={vi.fn()} onSearch={vi.fn()} />);
    expect(await screen.findByLabelText('上传历史缺陷')).toBeInTheDocument();
    expect(screen.queryByText('查一条规则')).toBeNull();
    unmount();
    open([{ filename: '需求.md', doc_type: 'prd', chunks: 9 }]);
    cleanup();
    render(<KnowledgeView canEdit notify={vi.fn()} onSearch={vi.fn()} />);
    expect(await screen.findByText('查一条规则')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '需求文档' })).toHaveTextContent('需求.md');
  });
});

describe('团队经验', () => {
  const note = (id: string, status: string, owner = 'qa_lin') => ({ note_id: id, tenant_id: 'default', title: id, content: '内容', status, owner_id: owner, module: 'general', applicable_version: 'v1.0', updated_at: '2026-12-22T00:00:00Z' }) as ExperienceNote;
  it('默认只给当前系统用，勾了才是所有系统；自己的草稿看得到', async () => {
    const onCreate = vi.fn(async () => true);
    render(<TeamView viewerId="qa_lin" canReview={false} busy={null} onReview={vi.fn()} onCreate={onCreate} notes={[note('草稿', 'DRAFT'), { ...note('通用的', 'PUBLISHED'), tenant_id: '*' }]} />);
    expect(screen.getByRole('radio', { name: /只有我看得到/ })).toBeInTheDocument();
    expect(screen.getByText('所有系统')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '记一条经验' }));
    fireEvent.change(screen.getByLabelText('标题'), { target: { value: '查子接口' } });
    fireEvent.change(screen.getByLabelText('内容'), { target: { value: '评论接口也要查' } });
    expect(screen.getByLabelText('所有系统都适用')).not.toBeChecked();
    fireEvent.click(screen.getByLabelText('所有系统都适用'));
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ title: '查子接口', everywhere: true })));
  });
  it('待审核的排最前、能筛选；不能发布自己提交的，测试人员看不到审核按钮', () => {
    const onReview = vi.fn();
    const props = { viewerId: 'qa_lead', busy: null, onReview, onCreate: vi.fn() };
    const notes = [note('已共享', 'PUBLISHED'), note('等审核', 'PENDING_REVIEW')];
    const { rerender } = render(<TeamView {...props} canReview notes={notes} />);
    expect(screen.getAllByRole('listitem').map((x) => x.querySelector('strong')!.textContent)).toEqual(['等审核', '已共享']);
    fireEvent.click(screen.getByRole('button', { name: '发布' }));
    expect(onReview).toHaveBeenCalledWith(notes[1], 'approve');
    fireEvent.click(screen.getByRole('radio', { name: /团队共享/ }));
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
    fireEvent.click(screen.getByRole('radio', { name: /全部/ }));
    rerender(<TeamView {...props} canReview notes={[note('我的', 'PENDING_REVIEW', 'qa_lead')]} />);
    expect(screen.getByRole('button', { name: '发布' })).toBeDisabled();
    rerender(<TeamView {...props} canReview={false} notes={notes} />);
    expect(screen.queryByRole('button', { name: '发布' })).toBeNull();
  });
});
