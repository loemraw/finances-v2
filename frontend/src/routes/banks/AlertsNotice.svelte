<script lang="ts">
	import { Notice } from '$lib/ui';
	import type { Alert } from './alerts';

	let { alerts }: { alerts: Alert[] } = $props();
</script>

{#if alerts.length > 0}
	<Notice tone="error" class="ui-alerts">
		<a class="ui-inline-link" href="/banks">
			{alerts.length === 1 ? alerts[0]?.text : `${alerts.length} problems with your banks`}
		</a>
	</Notice>
{/if}
