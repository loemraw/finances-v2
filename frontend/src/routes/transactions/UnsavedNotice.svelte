<script lang="ts">
	import { tick } from 'svelte';
	import { Button, Notice } from '$lib/ui';
	import Reason from './Reason.svelte';
	import { clearUnsaved, listUnsaved } from './unsaved.svelte';

	async function dismiss() {
		clearUnsaved();
		await tick();
		document.querySelector('h1')?.focus();
	}
</script>

{#if listUnsaved().length > 0}
	<div class="ui-section ui-unsaved">
		<Notice tone="error">
			<div class="ui-stack ui-stack--sm">
				{#each listUnsaved() as { what, reason }, index (index)}
					{#if reason.includes('\n')}
						<div>
							<p>{what}:</p>
							<Reason text={reason} />
						</div>
					{:else}
						<p>{what}: {reason}</p>
					{/if}
				{/each}
				<div><Button onclick={dismiss}>Dismiss</Button></div>
			</div>
		</Notice>
	</div>
{/if}
