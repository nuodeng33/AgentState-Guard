import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiClient } from '../api/client';
import { I18nProvider } from '../i18n/I18nProvider';
import TeamFilePreview from './TeamFilePreview';

const check = {
  path:'out/guide.html', state:'PASSED', run_id:'run', version_id:'version', sha256:'d'.repeat(64)
};
const saved = {
  ...check, bytes:192, text:'<p>Original</p>',
  html:'<style>p{color:#112233}</style><p>Saved</p><style>body{margin:0}</style>'
};
const proto = HTMLDialogElement.prototype;
const oldOpen = Object.getOwnPropertyDescriptor(proto,'showModal');
const oldClose = Object.getOwnPropertyDescriptor(proto,'close');

beforeEach(() => {
  Object.defineProperty(proto,'showModal',{configurable:true,value(this:HTMLDialogElement){ this.open=true; }});
  Object.defineProperty(proto,'close',{configurable:true,value(this:HTMLDialogElement){ this.open=false; }});
});

afterEach(() => {
  cleanup();
  document.getElementById('asg-preview-style')?.remove();
  if (oldOpen) Object.defineProperty(proto,'showModal',oldOpen);
  else Reflect.deleteProperty(proto,'showModal');
  if (oldClose) Object.defineProperty(proto,'close',oldClose);
  else Reflect.deleteProperty(proto,'close');
});

function fixture(response = saved) {
  const get = vi.fn(async () => response);
  const client = {get} as unknown as ApiClient;
  render(<I18nProvider systemLanguage="en-US">
    <TeamFilePreview client={client} workId="w" teamId="t" check={check}/>
  </I18nProvider>);
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'View checked file out/guide.html'}));
  return get;
}

describe('captured file preview', () => {
  it('carries the desktop style nonce into the isolated view, keeps source as text and closes', async () => {
    const marker = document.createElement('style');
    marker.id='asg-preview-style';
    marker.nonce='123456789012345678901234567890123456';
    document.head.append(marker);
    const get=fixture();
    const frame = await screen.findByTitle('Isolated preview out/guide.html') as HTMLIFrameElement;
    expect(get).toHaveBeenCalledWith('/api/v1/works/w/team/t/file?path=out%2Fguide.html&version_id=version&run_id=run');
    expect(frame.getAttribute('sandbox')).toBe('');
    expect(frame.getAttribute('referrerpolicy')).toBe('no-referrer');
    expect(frame.getAttribute('srcdoc')?.split('nonce="'+marker.nonce+'"')).toHaveLength(3);
    fireEvent.click(screen.getByRole('button',{name:'Phone'}));
    expect(frame.classList.contains('team-snapshot-phone')).toBe(true);
    fireEvent.click(screen.getByRole('button',{name:'Source'}));
    expect(screen.getByText(saved.text).tagName).toBe('PRE');
    expect(document.querySelector('iframe')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Close'}));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each(['sha256','version_id','run_id','path'])('rejects an inconsistent %s', async field => {
    fixture({...saved,[field]:'wrong'});
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(document.querySelector('iframe,pre')).toBeNull();
  });
});
