// Package gangtopology is a kube-scheduler Score plugin that places the pods of
// one distributed training job (a "gang") as close together as possible:
// same rack first, same block second, and inside the chosen rack it bin-packs
// GPUs so whole nodes stay free for the next big job.
//
// Why a Score plugin and not a Filter: placement locality is a preference,
// not a correctness rule. Kueue TAS (podset-required-topology) already gives
// the hard "must fit in one rack" guarantee at admission time; this plugin is
// the scheduler-side counterpart for jobs that did not ask for a hard
// constraint, and for clusters without Kueue.
//
// The scoring is a pure function (this file) so it can be tested without a
// scheduler; plugin.go only adapts the framework types to it.
package gangtopology

// Labels the plugin reads from nodes. They match the Kueue Topology levels in
// deploy/cluster/lab/kueue.yaml, so both layers talk about the same racks.
const (
	RackLabel  = "cloud.miniai.io/rack"
	BlockLabel = "cloud.miniai.io/block"
)

// NodeView is what scoring needs to know about one node.
type NodeView struct {
	Name     string
	Rack     string
	Block    string
	TotalGPU int64
	FreeGPU  int64
}

// Gang describes the job the pod belongs to.
type Gang struct {
	// Members is the number of pods in the gang (1 for a lone pod).
	Members int
	// PerPodGPU is the GPU request of one pod.
	PerPodGPU int64
	// PlacedRacks counts gang members that are already bound or assumed, by rack.
	PlacedRacks map[string]int
	// PlacedBlocks counts them by block.
	PlacedBlocks map[string]int
	// Placed is the total number of members already placed.
	Placed int
}

// Weights of the two terms. Locality dominates: a cross-rack hop costs more
// all-reduce bandwidth than a fragmented node costs utilisation.
const (
	localityWeight = 3
	packingWeight  = 1
	MaxScore       = 100
)

// Cluster aggregates free and total GPUs per rack from all nodes.
type Cluster struct {
	RackFree  map[string]int64
	RackTotal map[string]int64
	RackBlock map[string]string
}

// NewCluster builds the rack aggregates.
func NewCluster(nodes []NodeView) Cluster {
	c := Cluster{RackFree: map[string]int64{}, RackTotal: map[string]int64{}, RackBlock: map[string]string{}}
	for _, n := range nodes {
		c.RackFree[n.Rack] += n.FreeGPU
		c.RackTotal[n.Rack] += n.TotalGPU
		c.RackBlock[n.Rack] = n.Block
	}
	return c
}

// AnchorRack is the rack the gang is already "in": the one holding most placed
// members (ties broken by name for determinism). Empty if nothing is placed.
func (g Gang) AnchorRack() string {
	best, bestN := "", 0
	for r, n := range g.PlacedRacks {
		if n > bestN || (n == bestN && r < best) {
			best, bestN = r, n
		}
	}
	return best
}

// Locality scores how well this node keeps the gang together (0..100).
//
//   - Some members already placed: follow them. Same rack 100, same block 40.
//   - First member: choose the rack that can hold the *whole remaining gang*,
//     and among those the tightest one (best fit), so a later, bigger gang
//     still finds an empty rack. A rack that cannot hold the gang scores in
//     proportion to how much of it it can hold, capped below any rack that can.
func Locality(n NodeView, g Gang, c Cluster) int64 {
	if anchor := g.AnchorRack(); anchor != "" {
		switch {
		case n.Rack == anchor:
			return MaxScore
		case n.Block != "" && g.PlacedBlocks[n.Block] > 0:
			return 40
		default:
			return 0
		}
	}
	demand := int64(g.Members-g.Placed) * g.PerPodGPU
	if demand <= 0 {
		return MaxScore
	}
	free, total := c.RackFree[n.Rack], c.RackTotal[n.Rack]
	if free >= demand {
		if total == 0 {
			return MaxScore
		}
		// 60..100: emptier racks score lower (keep them for bigger gangs).
		return MaxScore - 40*(free-demand)/total
	}
	// 0..50: partial fit.
	return 50 * free / demand
}

// Packing scores how full this node becomes after the pod lands (0..100):
// best fit on the node, which keeps whole nodes free.
func Packing(n NodeView, perPod int64) int64 {
	if n.TotalGPU == 0 || n.FreeGPU < perPod {
		return 0
	}
	return MaxScore * (n.TotalGPU - (n.FreeGPU - perPod)) / n.TotalGPU
}

// Score is the final node score (0..100).
func Score(n NodeView, g Gang, c Cluster) int64 {
	return (localityWeight*Locality(n, g, c) + packingWeight*Packing(n, g.PerPodGPU)) /
		(localityWeight + packingWeight)
}
