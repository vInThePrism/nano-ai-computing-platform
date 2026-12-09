package gangtopology

import (
	"context"
	"fmt"

	v1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/runtime"
	corelisters "k8s.io/client-go/listers/core/v1"
	fwk "k8s.io/kube-scheduler/framework"
)

// Name is the plugin name used in KubeSchedulerConfiguration.
const Name = "GangTopology"

// GPUResource is the extended resource the device plugin (or KWOK) advertises.
const GPUResource v1.ResourceName = "nvidia.com/gpu"

// Labels that identify a gang. The first one present wins:
//   - scheduler-plugins PodGroup (Coscheduling)
//   - Kubernetes Job (an Indexed Job is how Kueue and this platform express gangs)
var gangLabels = []string{
	"scheduling.x-k8s.io/pod-group",
	"batch.kubernetes.io/job-name",
}

const stateKey fwk.StateKey = Name

// GangTopology implements PreScore + Score.
type GangTopology struct {
	handle fwk.Handle
	pods   corelisters.PodLister
}

var (
	_ fwk.PreScorePlugin = &GangTopology{}
	_ fwk.ScorePlugin    = &GangTopology{}
)

// New is the plugin factory registered in cmd/miniai-scheduler.
func New(_ context.Context, _ runtime.Object, h fwk.Handle) (fwk.Plugin, error) {
	return &GangTopology{handle: h, pods: h.SharedInformerFactory().Core().V1().Pods().Lister()}, nil
}

// Name implements fwk.Plugin.
func (p *GangTopology) Name() string { return Name }

type cycleState struct {
	gang    Gang
	cluster Cluster
}

func (s *cycleState) Clone() fwk.StateData { return s }

// PodGPU sums the GPU requests of a pod's app containers.
func PodGPU(pod *v1.Pod) int64 {
	var n int64
	for _, c := range pod.Spec.Containers {
		if q, ok := c.Resources.Requests[GPUResource]; ok {
			n += q.Value()
		}
	}
	return n
}

// GangKey returns (label, value) identifying the pod's gang, or ("", "").
func GangKey(pod *v1.Pod) (string, string) {
	for _, l := range gangLabels {
		if v := pod.Labels[l]; v != "" {
			return l, v
		}
	}
	return "", ""
}

func nodeView(ni fwk.NodeInfo) NodeView {
	n := ni.Node()
	total := ni.GetAllocatable().GetScalarResources()[GPUResource]
	used := ni.GetRequested().GetScalarResources()[GPUResource]
	return NodeView{
		Name: n.Name, Rack: n.Labels[RackLabel], Block: n.Labels[BlockLabel],
		TotalGPU: total, FreeGPU: total - used,
	}
}

// PreScore computes the gang picture once per scheduling cycle: how many
// members the gang has, and where already-bound or assumed members sit.
// Assumed pods are in the snapshot, so members scheduled earlier in the same
// Coscheduling Permit wait are seen even before they are bound.
func (p *GangTopology) PreScore(_ context.Context, state fwk.CycleState, pod *v1.Pod, _ []fwk.NodeInfo) *fwk.Status {
	perPod := PodGPU(pod)
	if perPod == 0 {
		return fwk.NewStatus(fwk.Skip)
	}
	all, err := p.handle.SnapshotSharedLister().NodeInfos().List()
	if err != nil {
		return fwk.AsStatus(err)
	}
	views := make([]NodeView, 0, len(all))
	for _, ni := range all {
		views = append(views, nodeView(ni))
	}
	g := Gang{Members: 1, PerPodGPU: perPod, PlacedRacks: map[string]int{}, PlacedBlocks: map[string]int{}}
	if label, value := GangKey(pod); label != "" {
		sel := labels.SelectorFromSet(labels.Set{label: value})
		members, err := p.pods.Pods(pod.Namespace).List(sel)
		if err != nil {
			return fwk.AsStatus(fmt.Errorf("listing gang %s=%s: %w", label, value, err))
		}
		if len(members) > 0 {
			g.Members = len(members)
		}
		for _, ni := range all {
			for _, pi := range ni.GetPods() {
				other := pi.GetPod()
				if other.Namespace != pod.Namespace || other.UID == pod.UID || other.Labels[label] != value {
					continue
				}
				v := nodeView(ni)
				g.PlacedRacks[v.Rack]++
				g.PlacedBlocks[v.Block]++
				g.Placed++
			}
		}
	}
	state.Write(stateKey, &cycleState{gang: g, cluster: NewCluster(views)})
	return nil
}

// Score implements fwk.ScorePlugin.
func (p *GangTopology) Score(_ context.Context, state fwk.CycleState, _ *v1.Pod, ni fwk.NodeInfo) (int64, *fwk.Status) {
	data, err := state.Read(stateKey)
	if err != nil {
		return 0, fwk.AsStatus(err)
	}
	s, ok := data.(*cycleState)
	if !ok {
		return 0, fwk.AsStatus(fmt.Errorf("unexpected state type %T", data))
	}
	return Score(nodeView(ni), s.gang, s.cluster), nil
}

// ScoreExtensions implements fwk.ScorePlugin; scores are already 0..100.
func (p *GangTopology) ScoreExtensions() fwk.ScoreExtensions { return nil }
