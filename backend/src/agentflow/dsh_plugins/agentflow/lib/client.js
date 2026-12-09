window.__ModuleLoader__.load({
  id: '@agentflow/dsh-ui',
  factory: require => {
    const React = require('react')
    const panelId = 'agentflow'
    function AgentFlowPanel() {
      return React.createElement('iframe', {
        title: 'AgentFlow 工作台',
        src: '/agentflow/',
        style: { display: 'block', width: '100%', height: '100%', border: 0, background: '#fff' },
      })
    }
    function AgentFlowIcon({ size }) {
      return React.createElement('span', {
        'aria-hidden': 'true',
        style: { display: 'inline-grid', placeItems: 'center', width: size, height: size,
          fontSize: Math.max(9, size * .52), fontWeight: 700, borderRadius: 4,
          color: '#fff', background: '#537d67' },
      }, 'AF')
    }
    function apply(ctx) {
      ctx.slots.inject('main', () => ctx.slots.register(
        { name: 'main', key: panelId }, AgentFlowPanel))
      ctx.slots.inject('sidebar.panellist', () => ctx.slots.register(
        { name: 'sidebar.panellist', id: panelId, order: 1, label: () => 'AgentFlow' },
        AgentFlowIcon))
      ctx.layout.selectPanel(panelId)
    }
    return { inject: ['slots', 'layout'], apply }
  },
})
