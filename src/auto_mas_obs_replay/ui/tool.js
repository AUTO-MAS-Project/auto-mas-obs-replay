globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, icons, blocks, host } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h } = vue
  const customFields = new Set([
    'check',
    'test_save',
    'diagnostic',
    'failed',
    'location',
    'open_location',
  ])

  return defineComponent({
    name: 'ObsReplayTool',
    props: { panel: { type: Object, required: true } },
    setup(props) {
      const panel = host.usePanel(props.panel)
      const form = {
        ...panel,
        groups: computed(() =>
          panel.groups.value.map(group => ({
            ...group,
            hints: group.hints.filter(hint => !customFields.has(hint.field)),
          }))
        ),
      }

      const replay = computed(() => panel.groups.value.find(group => group.name === 'replay'))
      function action(field, icon) {
        const hint = replay.value?.hints.find(item => item.field === field)
        if (!hint) return null
        return h(
          antd.Button,
          {
            disabled: panel.locked.value || panel.busy.value || !hint.editable,
            loading: hint.state !== 'idle',
            onClick: async () => {
              try {
                await panel.runAction('replay', field)
              } catch {
                panel.notify('error', panel.t('panel.unavailable'))
              }
            },
          },
          {
            icon: () => h(icon),
            default: () => panel.t('replay.' + field + '.label'),
          }
        )
      }

      return () => {
        const { diagnostic, failed, location } = panel.values.value.replay ?? {}
        return h('div', { class: 'obs-replay-tool' }, [
          h(blocks.DeclarativeGroup, { panel: form, groups: ['replay'] }),
          h('div', { class: 'obs-replay-toolbar' }, [
            h('span', { class: 'obs-replay-title' }, panel.t('replay.diagnostic.label')),
            action('check', icons.ApiOutlined),
            action('test_save', icons.SaveOutlined),
          ]),
          h(
            antd.Alert,
            {
              role: 'status',
              showIcon: true,
              type: failed ? 'error' : diagnostic ? 'success' : 'info',
            },
            {
              message: () =>
                h('div', { class: 'obs-replay-result' }, [
                  h('div', { class: 'obs-replay-text' }, [
                    h('div', {}, diagnostic || panel.t('panel.idle')),
                    location && h('div', { class: 'obs-replay-path' }, location),
                  ]),
                  location && action('open_location', icons.FolderOpenOutlined),
                ]),
            }
          ),
        ])
      }
    },
  })
})()
