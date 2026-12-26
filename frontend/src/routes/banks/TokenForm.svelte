<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { reasonFor } from '$lib/api/client';
	import { Button, focusFirstInvalid, Notice, startOn, TextField } from '$lib/ui';

	interface Props {
		title: string;
		action: string;
		/** Whether anything on the page is running. */
		busy: boolean;
		/** Whether to start in the field, for someone who has just opened this. */
		startsHere?: boolean;
		/** Exchange the token. Raises if it's refused, and then the token stays typed. */
		onuse: (token: string) => Promise<void>;
		oncancel?: () => void;
	}

	let { title, action, busy, startsHere = false, onuse, oncancel }: Props = $props();

	let token = $state('');
	let missing = $state<string | undefined>();
	let error = $state<string | null>(null);
	let connecting = $state(false);
	let form: HTMLFormElement | undefined = $state();
	let isGone = false;

	const id = $props.id();

	async function use(event: SubmitEvent) {
		event.preventDefault();
		if (busy || connecting) {
			return;
		}
		error = null;
		missing = token.trim() ? undefined : 'Paste the setup token';
		if (missing) {
			void focusFirstInvalid(form);
			return;
		}
		connecting = true;
		try {
			await onuse(token);
		} catch (err) {
			if (!isGone) {
				error = reasonFor(err);
			}
		}
		connecting = false;
	}

	onDestroy(() => {
		isGone = true;
	});

	onMount(() => {
		if (startsHere) {
			startOn(form?.querySelector('input'));
		}
	});
</script>

<form class="ui-panel" aria-labelledby="{id}-title" novalidate onsubmit={use} bind:this={form}>
	<div class="ui-form">
		<h2 id="{id}-title" class="ui-panel__title">{title}</h2>
		<p>
			SimpleFIN reads your accounts at your banks, and gives this app a setup token that works once.
		</p>
		<p>
			<a
				class="ui-inline-link"
				href="https://bridge.simplefin.org/simplefin/create"
				target="_blank"
				rel="noreferrer">Get a setup token</a
			>
		</p>
		<TextField label="Setup token" mono bind:value={token} error={missing} />
		{#if error}
			<Notice tone="error">{error}</Notice>
		{/if}
		<div class="ui-form__actions">
			<Button type="submit" variant="primary" disabled={busy || connecting}>
				{connecting ? 'Connecting…' : action}
			</Button>
			{#if oncancel}
				<Button disabled={connecting} onclick={oncancel}>Cancel</Button>
			{/if}
		</div>
	</div>
</form>
