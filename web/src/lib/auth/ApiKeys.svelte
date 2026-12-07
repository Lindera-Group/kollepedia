<script lang="ts">
  /** Personal API keys on the profile page: the user's own rights for
   * their own tools (MCP). A key reads unless it is made to write as well;
   * that choice is made here, once, and shown on the key ever after. A key
   * is shown once, when it is made; afterwards only its name and first
   * characters remain. Revoking is hard to undo — the key is gone — so it
   * asks first, in place. */
  import {
    createApiKey,
    listApiKeys,
    revokeApiKey,
    type ApiKeyCreatedOut,
    type ApiKeyOut
  } from '$lib/api';
  import { errorMessage } from '$lib/errors';
  import { formatDate, t } from '$lib/i18n.svelte';

  let { superAdmin = false }: { superAdmin?: boolean } = $props();

  let keys = $state<ApiKeyOut[]>([]);
  let status = $state<'loading' | 'idle' | 'creating' | 'revoking' | 'error'>('loading');
  let loadError = $state<string | null>(null);
  let actionError = $state<string | null>(null);
  let notice = $state<string | null>(null);

  let nameInput = $state('');
  let mayWrite = $state(false);
  let fresh = $state<ApiKeyCreatedOut | null>(null);
  let copied = $state<'key' | 'command' | null>(null);
  let pendingRevoke = $state<string | null>(null);

  const busy = $derived(status === 'creating' || status === 'revoking');
  const endpoint = $derived(
    `${typeof window === 'undefined' ? '' : window.location.origin}/mcp`
  );
  const command = $derived(
    fresh
      ? `claude mcp add --transport http kollepedia ${endpoint} --header "Authorization: Bearer ${fresh.key}"`
      : ''
  );

  $effect(() => {
    if (superAdmin) {
      status = 'idle';
      return;
    }
    let cancelled = false;
    listApiKeys()
      .then((result) => {
        if (cancelled) return;
        keys = result;
        status = 'idle';
      })
      .catch((e) => {
        if (cancelled) return;
        loadError = errorMessage(e);
        status = 'error';
      });
    return () => {
      cancelled = true;
    };
  });

  async function create(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (busy) return;
    const name = nameInput.trim();
    if (!name) return;
    actionError = null;
    notice = null;
    status = 'creating';
    try {
      const made = await createApiKey(name, mayWrite ? 'write' : 'read');
      fresh = made;
      copied = null;
      const { key: _key, ...listed } = made;
      keys = [listed, ...keys];
      nameInput = '';
      mayWrite = false;
    } catch (e) {
      actionError = t('profile.keys_create_error', { error: errorMessage(e) });
    } finally {
      status = 'idle';
    }
  }

  async function revoke(key: ApiKeyOut): Promise<void> {
    if (busy) return;
    actionError = null;
    notice = null;
    status = 'revoking';
    try {
      await revokeApiKey(key.id);
      keys = keys.filter((k) => k.id !== key.id);
      if (fresh?.id === key.id) fresh = null;
      notice = t('profile.keys_revoked', { name: key.name });
    } catch (e) {
      actionError = t('profile.keys_revoke_error', { error: errorMessage(e) });
    } finally {
      pendingRevoke = null;
      status = 'idle';
    }
  }

  async function copy(kind: 'key' | 'command'): Promise<void> {
    if (!fresh) return;
    try {
      await navigator.clipboard.writeText(kind === 'key' ? fresh.key : command);
      copied = kind;
      setTimeout(() => (copied = null), 2500);
    } catch {
      /* clipboard unavailable — the fields are selectable */
    }
  }

  function selectAll(event: FocusEvent): void {
    (event.currentTarget as HTMLInputElement).select();
  }
</script>

<section class="card ui block" aria-labelledby="profile-keys">
  <h2 id="profile-keys">{t('profile.keys_h2')}</h2>
  <p class="fine hint">
    {t('profile.keys_hint')}
    <a href="/manual#mcp">{t('profile.keys_manual_link')}</a>
  </p>

  {#if superAdmin}
    <p class="muted">{t('profile.keys_super_admin')}</p>
  {:else if status === 'loading'}
    <p class="muted">{t('profile.keys_loading')}</p>
  {:else if status === 'error' && loadError}
    <p class="error" role="alert">{t('profile.keys_load_error', { error: loadError })}</p>
  {:else}
    {#if fresh}
      <div class="fresh" role="status">
        <h3>{t('profile.keys_new_h3')}</h3>
        <p class="fine">
          {t('profile.keys_new_hint')}
          {#if fresh.scope === 'write'}{t('profile.keys_new_write_hint')}{/if}
        </p>
        <div class="field">
          <label class="field-label" for="profile-key-fresh">{t('profile.keys_new_key_label')}</label>
          <div class="copy-row">
            <input
              id="profile-key-fresh"
              class="input mono copy-field"
              type="text"
              readonly
              value={fresh.key}
              onfocus={selectAll}
              spellcheck="false"
            />
            <button type="button" class="btn" onclick={() => copy('key')}>
              {copied === 'key' ? t('profile.keys_copied') : t('profile.keys_copy')}
            </button>
          </div>
        </div>
        <div class="field">
          <label class="field-label" for="profile-key-command"
            >{t('profile.keys_new_command_label')}</label
          >
          <div class="copy-row">
            <input
              id="profile-key-command"
              class="input mono copy-field"
              type="text"
              readonly
              value={command}
              onfocus={selectAll}
              spellcheck="false"
            />
            <button type="button" class="btn" onclick={() => copy('command')}>
              {copied === 'command' ? t('profile.keys_copied') : t('profile.keys_copy')}
            </button>
          </div>
        </div>
        <button type="button" class="btn btn-quiet" onclick={() => (fresh = null)}>
          {t('profile.keys_new_done')}
        </button>
      </div>
    {/if}

    {#if keys.length}
      <ul class="keys" aria-label={t('profile.keys_list_label')}>
        {#each keys as key (key.id)}
          <li>
            <div class="key-main">
              <span class="key-name">{key.name}</span>
              <span class="key-facts">
                <span class="mono key-prefix">{key.prefix}…</span>
                <span class="pill">
                  {key.scope === 'write'
                    ? t('profile.keys_scope_write')
                    : t('profile.keys_scope_read')}
                </span>
              </span>
              <span class="fine">
                {t('profile.keys_created', { date: formatDate(key.created_at) })}
                ·
                {key.last_used_at
                  ? t('profile.keys_last_used', { date: formatDate(key.last_used_at) })
                  : t('profile.keys_never_used')}
              </span>
            </div>
            {#if pendingRevoke === key.id}
              <span class="confirm" role="alert">
                {t('profile.keys_revoke_confirm', { name: key.name })}
                <button
                  type="button"
                  class="btn btn-danger"
                  disabled={busy}
                  onclick={() => revoke(key)}
                >
                  {t('profile.keys_revoke_yes')}
                </button>
                <button
                  type="button"
                  class="btn btn-quiet"
                  disabled={busy}
                  onclick={() => (pendingRevoke = null)}
                >
                  {t('common.cancel')}
                </button>
              </span>
            {:else}
              <button
                type="button"
                class="btn btn-quiet"
                disabled={busy}
                aria-label={t('profile.keys_revoke_label', { name: key.name })}
                onclick={() => (pendingRevoke = key.id)}
              >
                {t('profile.keys_revoke')}
              </button>
            {/if}
          </li>
        {/each}
      </ul>
    {:else}
      <p class="muted empty">{t('profile.keys_empty')}</p>
    {/if}

    {#if notice}<p class="success" role="status">{notice}</p>{/if}
    {#if actionError}<p class="error" role="alert">{actionError}</p>{/if}

    <form onsubmit={create} aria-label={t('profile.keys_create')}>
      <div class="field">
        <label class="field-label" for="profile-key-name">{t('profile.keys_name_label')}</label>
        <input
          id="profile-key-name"
          class="input full"
          type="text"
          maxlength="60"
          bind:value={nameInput}
          placeholder={t('profile.keys_name_placeholder')}
          disabled={busy}
        />
      </div>
      <div class="field">
        <label class="check" for="profile-key-write">
          <input id="profile-key-write" type="checkbox" bind:checked={mayWrite} disabled={busy} />
          {t('profile.keys_write_check')}
        </label>
        <p class="fine check-hint">{t('profile.keys_write_hint')}</p>
      </div>
      <button type="submit" class="btn btn-primary" disabled={busy || !nameInput.trim()}>
        {status === 'creating' ? t('profile.keys_creating') : t('profile.keys_create')}
      </button>
    </form>
  {/if}
</section>

<style>
  .block {
    margin-bottom: var(--space-6);
  }

  .block h2 {
    margin-bottom: var(--space-2);
  }

  .hint {
    margin-bottom: var(--space-4);
  }

  .fine {
    font-size: var(--text-xs);
    color: var(--ink-3);
    line-height: 1.5;
  }

  p.fine {
    margin-top: 0;
  }

  .muted {
    color: var(--ink-3);
    font-size: var(--text-sm);
  }

  .empty {
    margin: 0 0 var(--space-4);
  }

  .fresh {
    border: 1px solid var(--ins-strong);
    border-radius: var(--radius-md);
    background: var(--ins-wash);
    padding: var(--space-4);
    margin-bottom: var(--space-4);
  }

  .fresh h3 {
    font-size: var(--text-lg);
    margin: 0 0 var(--space-1);
  }

  .fresh p.fine {
    color: var(--ink-2);
    margin-bottom: var(--space-3);
  }

  .field {
    margin-bottom: var(--space-3);
  }

  .full {
    width: 100%;
  }

  .copy-row {
    display: flex;
    gap: var(--space-2);
  }

  .copy-field {
    flex: 1;
    min-width: 0;
  }

  .keys {
    list-style: none;
    margin: 0 0 var(--space-4);
    padding: 0;
    border-top: 1px solid var(--line);
  }

  .keys li {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    flex-wrap: wrap;
    padding: var(--space-3) 0;
    border-bottom: 1px solid var(--line);
  }

  .key-main {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  .key-name {
    font-size: var(--text-base);
    overflow-wrap: anywhere;
  }

  .key-facts {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex-wrap: wrap;
  }

  .key-prefix {
    font-size: var(--text-sm);
    color: var(--ink-2);
  }

  .check {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
    cursor: pointer;
  }

  .check-hint {
    margin: var(--space-1) 0 0;
  }

  .confirm {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    flex-wrap: wrap;
    font-size: var(--text-sm);
    color: var(--ink-2);
    max-width: 46ch;
  }

  .success {
    font-size: var(--text-sm);
    color: var(--ins-strong);
    margin: 0 0 var(--space-3);
  }

  .error {
    font-size: var(--text-sm);
    color: var(--del-strong);
    margin: 0 0 var(--space-3);
  }

  @media (max-width: 640px) {
    .copy-row {
      flex-direction: column;
    }
  }
</style>
