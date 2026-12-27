<script lang="ts">
	import { tick } from 'svelte';
	import { Button, Notice } from '$lib/ui';
	import SaveFailure from './SaveFailure.svelte';
	import { dismissUnsaved, listUnsaved } from './unsaved.svelte';

	async function dismiss() {
		dismissUnsaved();
		await tick();
		document.querySelector('h1')?.focus();
	}
</script>

{#if listUnsaved().length > 0}
	<div class="ui-section ui-unsaved">
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				{#each listUnsaved() as told, index (index)}
					<SaveFailure {...told} />
				{/each}
				<div><Button onclick={dismiss}>Dismiss</Button></div>
			</div>
		</Notice>
	</div>
{/if}
