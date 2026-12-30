import '@testing-library/jest-dom';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { hubApi, type TargetProfile } from './api';
import { TargetSetup } from './TargetSetup';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const profile: TargetProfile = { id: 'default', name: '', base_url: 'http://t', cleanup_path: '', web_url: '', code_dir: '', custom: true, roles: [{ role: 'buyer', description: '买家', has_token: true, username: '', has_password: false }] };

const systems = [{ id: 'default', name: 't', url: 'http://t', custom: true }, { id: 'sys_1', name: '商城', url: 'http://shop', custom: true }];

describe('存多个系统', () => {
  const show = async (current: string) => {
    vi.spyOn(hubApi, 'getTargetProfile').mockResolvedValue({ ...profile, id: current });
    const onSwitch = vi.fn();
    render(<TargetSetup systems={systems} current={current} canEdit reachable notify={vi.fn()} onSwitch={onSwitch} onChanged={() => {}} />);
    await screen.findByText('测试角色');
    return onSwitch;
  };

  it('点一下就切；新加的保存后自动切过去', async () => {
    const onSwitch = await show('default');
    fireEvent.click(screen.getByRole('button', { name: '切换' }));
    expect(onSwitch).toHaveBeenCalledWith('sys_1', '已切到商城');
    const add = vi.spyOn(hubApi, 'addSystem').mockResolvedValue({ ...profile, id: 'sys_2' });
    fireEvent.click(screen.getByRole('button', { name: '添加系统' }));
    fireEvent.change(screen.getByLabelText('名字'), { target: { value: '客服系统' } });
    fireEvent.change(screen.getByLabelText('地址'), { target: { value: 'http://crm' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(onSwitch).toHaveBeenCalledWith('sys_2', '已添加并切过来。接着到“知识库”上传它的文档', undefined));
    expect(add.mock.calls[0][0]).toMatchObject({ name: '客服系统', base_url: 'http://crm' });
  });

  it('删除要确认，说清后果，删完回到默认的', async () => {
    const onSwitch = await show('sys_1');
    const remove = vi.spyOn(hubApi, 'removeTargetProfile').mockResolvedValue(profile);
    fireEvent.click(screen.getByRole('button', { name: '删除' }));
    expect(screen.getByText('它的问题、套件和资料会一起看不到')).toBeInTheDocument();
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(onSwitch).toHaveBeenCalledWith('default', '已删除'));
  });
});

describe('保存被测系统时顺手试登录', () => {
  it.each([
    [{ ok: true, text: '测试角色都能登录' }, '测试角色都能登录', undefined],
    [{ ok: false, text: 'buyer 登录不上被测系统' }, 'buyer 登录不上被测系统', 'danger'],
    [{ ok: true, text: '' }, '', undefined],
  ])('%o', async (login, said, tone) => {
    vi.spyOn(hubApi, 'getTargetProfile').mockResolvedValue(profile);
    vi.spyOn(hubApi, 'saveTargetProfile').mockResolvedValue({ ...profile, login });
    const notify = vi.fn();
    render(<TargetSetup systems={systems.slice(0, 1)} current="default" canEdit reachable notify={notify} onSwitch={() => {}} onChanged={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: '修改' }));
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(notify).toHaveBeenCalledWith(`已保存。${said}`, tone));
  });
});
