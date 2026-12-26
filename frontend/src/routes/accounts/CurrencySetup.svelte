<script lang="ts">
	import { onDestroy } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { Button, focusFirstInvalid, Notice, PageHeader, TextField } from '$lib/ui';
	import { BASE_ASSET_KEY, MAX_LENGTH, saveAsset, type CreatedAsset } from './data';
	import SavingNote from './SavingNote.svelte';

	let { onsaved }: { onsaved: () => Promise<void> } = $props();

	let name = $state('');
	let code = $state('');
	let errors = $state<{ name?: string; code?: string }>({});
	let error = $state<string | null>(null);
	let saving = $state(false);
	let created: CreatedAsset | null = null;
	let isGone = false;
	let form: HTMLFormElement | undefined = $state();

	async function save(event: SubmitEvent) {
		event.preventDefault();
		if (saving) {
			return;
		}
		const currency = { name: name.trim(), code: code.trim().toUpperCase() };
		errors = {
			name: currency.name ? undefined : 'Enter a name',
			code: currency.code ? undefined : 'Enter a currency code'
		};
		if (errors.name || errors.code) {
			void focusFirstInvalid(form);
			return;
		}
		saving = true;
		error = null;
		try {
			const assets = await unwrap(api.GET('/api/assets'));
			let id = assets.find((a) => a.symbol === currency.code && a.id !== created?.id)?.id;
			if (id === undefined) {
				created = await saveAsset(created, currency.name, currency.code);
				id = created.id;
			}
			await unwrap(
				api.PUT('/api/settings/{key}', {
					params: { path: { key: BASE_ASSET_KEY } },
					body: { value: String(id), reason: 'Choose main currency' }
				})
			);
			if (!isGone) {
				await onsaved();
			}
		} catch (err) {
			error = reasonFor(err);
		} finally {
			saving = false;
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<PageHeader
	standalone
	title="Choose your main currency"
	lead="Net worth and the value of every account are shown in it."
/>

<form class="ui-form" novalidate onsubmit={save} bind:this={form}>
	<div class="ui-form__row">
		<TextField
			label="Currency name"
			class="ui-field--grow"
			maxlength={MAX_LENGTH.name}
			bind:value={name}
			error={errors.name}
			hint="For example, US Dollar"
		/>
		<TextField
			label="Currency code"
			class="ui-field--short"
			mono
			maxlength={MAX_LENGTH.ticker}
			bind:value={code}
			error={errors.code}
			hint="For example, USD"
		/>
	</div>
	{#if error}
		<Notice tone="error">{error}</Notice>
	{/if}
	<div class="ui-form__actions">
		<Button type="submit" variant="primary">Save currency</Button>
		<SavingNote {saving} />
	</div>
</form>
