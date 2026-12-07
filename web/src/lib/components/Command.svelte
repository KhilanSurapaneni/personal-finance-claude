<script lang="ts">
	import Icon from './Icon.svelte';

	/** A CLI command to run on the Mac, with a copy button. The dashboard itself never acts. */
	let { command }: { command: string } = $props();
	let copied = $state(false);

	async function copy(): Promise<void> {
		try {
			await navigator.clipboard.writeText(command);
			copied = true;
			setTimeout(() => (copied = false), 1500);
		} catch {
			copied = false; // clipboard blocked: the command is still selectable
		}
	}
</script>

<div class="cmd">
	<code>{command}</code>
	<button type="button" onclick={copy} aria-label={copied ? 'Copied' : 'Copy command'}>
		<Icon name={copied ? 'check' : 'copy'} size={16} />
		<span>{copied ? 'Copied' : 'Copy'}</span>
	</button>
</div>

<style>
	.cmd {
		display: flex;
		align-items: center;
		gap: 8px;
		margin-top: 8px;
		padding: 4px 4px 4px 12px;
		border-radius: var(--radius-sm);
		background: var(--surface-2);
	}
	code {
		flex: 1;
		min-width: 0;
		padding: 6px 0;
		font-family: ui-monospace, 'SF Mono', Menlo, monospace;
		font-size: var(--t-micro);
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		user-select: all;
	}
	button {
		flex: none;
		display: inline-flex;
		align-items: center;
		gap: 5px;
		min-height: 40px;
		padding: 0 12px;
		border: 0;
		border-radius: 10px;
		background: var(--surface);
		color: var(--fg);
		font-size: var(--t-small);
		font-weight: 550;
		cursor: pointer;
	}
</style>
