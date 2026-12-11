package gangtopology

import (
	"fmt"
	"math/rand"
	"sort"
	"testing"
)

func lab(free ...int64) []NodeView {
	// 2 racks x 2 nodes x 8 GPUs, like deploy/cluster/lab/nodes.yaml
	names := []string{"r1-n1", "r1-n2", "r2-n1", "r2-n2"}
	out := make([]NodeView, len(free))
	for i, f := range free {
		rack := fmt.Sprintf("rack-%d", i/2+1)
		out[i] = NodeView{Name: names[i], Rack: rack, Block: "block-1", TotalGPU: 8, FreeGPU: f}
	}
	return out
}

func newGang(members int, perPod int64) Gang {
	return Gang{Members: members, PerPodGPU: perPod, PlacedRacks: map[string]int{}, PlacedBlocks: map[string]int{}}
}

// place schedules a gang pod by pod, the way kube-scheduler does (one pod per
// cycle, assumed pods visible to the next cycle), and returns node names.
func place(nodes []NodeView, members int, perPod int64, pick func([]NodeView, Gang, Cluster) int) []string {
	g := newGang(members, perPod)
	var out []string
	for i := 0; i < members; i++ {
		idx := pick(nodes, g, NewCluster(nodes))
		if idx < 0 {
			return nil
		}
		nodes[idx].FreeGPU -= perPod
		g.PlacedRacks[nodes[idx].Rack]++
		g.PlacedBlocks[nodes[idx].Block]++
		g.Placed++
		out = append(out, nodes[idx].Name)
	}
	return out
}

func pickBest(nodes []NodeView, g Gang, c Cluster) int {
	best, bestScore := -1, int64(-1)
	for i, n := range nodes {
		if n.FreeGPU < g.PerPodGPU {
			continue // Filter (NodeResourcesFit)
		}
		if s := Score(n, g, c); s > bestScore {
			best, bestScore = i, s
		}
	}
	return best
}

// The rack-packing lab scenario, as a unit test: r1-n1 already has 4 GPUs in
// use. A 3x4 job must stay in rack-1 (exactly 12 free) and fill r1-n1 first;
// rack-2 then stays whole for a 2x8 job.
func TestLabScenario(t *testing.T) {
	nodes := lab(4, 8, 8, 8)
	ddp := place(nodes, 3, 4, pickBest)
	sort.Strings(ddp)
	if want := []string{"r1-n1", "r1-n2", "r1-n2"}; fmt.Sprint(ddp) != fmt.Sprint(want) {
		t.Fatalf("ddp placed on %v, want %v", ddp, want)
	}
	big := place(nodes, 2, 8, pickBest)
	sort.Strings(big)
	if want := []string{"r2-n1", "r2-n2"}; fmt.Sprint(big) != fmt.Sprint(want) {
		t.Fatalf("big placed on %v, want %v", big, want)
	}
}

func TestLocalityFollowsPlacedMembers(t *testing.T) {
	g := newGang(4, 8)
	g.PlacedRacks["rack-2"] = 2
	g.PlacedBlocks["block-1"] = 2
	g.Placed = 2
	c := NewCluster(lab(8, 8, 0, 0))
	same := NodeView{Rack: "rack-2", Block: "block-1", TotalGPU: 8, FreeGPU: 8}
	sameBlock := NodeView{Rack: "rack-1", Block: "block-1", TotalGPU: 8, FreeGPU: 8}
	other := NodeView{Rack: "rack-9", Block: "block-9", TotalGPU: 8, FreeGPU: 8}
	if a, b, o := Locality(same, g, c), Locality(sameBlock, g, c), Locality(other, g, c); !(a > b && b > o) {
		t.Fatalf("want same rack > same block > elsewhere, got %d %d %d", a, b, o)
	}
}

func TestLocalityPrefersTightestRackThatFits(t *testing.T) {
	// rack-1 has 12 free, rack-2 has 16 free; a 12-GPU gang should pick rack-1,
	// and both must beat a rack that cannot hold the gang at all.
	nodes := []NodeView{
		{Rack: "rack-1", TotalGPU: 8, FreeGPU: 4}, {Rack: "rack-1", TotalGPU: 8, FreeGPU: 8},
		{Rack: "rack-2", TotalGPU: 8, FreeGPU: 8}, {Rack: "rack-2", TotalGPU: 8, FreeGPU: 8},
		{Rack: "rack-3", TotalGPU: 8, FreeGPU: 8}, {Rack: "rack-3", TotalGPU: 8, FreeGPU: 0},
	}
	c, g := NewCluster(nodes), newGang(3, 4)
	r1, r2, r3 := Locality(nodes[1], g, c), Locality(nodes[2], g, c), Locality(nodes[4], g, c)
	if !(r1 > r2 && r2 > r3) {
		t.Fatalf("want tight fit > loose fit > no fit, got %d %d %d", r1, r2, r3)
	}
}

func TestPacking(t *testing.T) {
	cases := []struct {
		free, perPod, want int64
	}{
		{8, 8, 100}, // fills the node
		{8, 4, 50},
		{4, 4, 100},
		{2, 4, 0}, // does not fit
	}
	for _, c := range cases {
		if got := Packing(NodeView{TotalGPU: 8, FreeGPU: c.free}, c.perPod); got != c.want {
			t.Errorf("Packing(free=%d, pod=%d) = %d, want %d", c.free, c.perPod, got, c.want)
		}
	}
}

// ---------------------------------------------------------------- replay
//
// Same arrival stream, three placement policies, on a 4 rack x 4 node x 8 GPU
// cluster. A job is placed all-or-nothing when it arrives (as if a gang layer
// sat in front) or rejected. This is the statistical version of the lab
// scenario, which can only show one roll of the dice.

type policy struct {
	name string
	pick func(nodes []NodeView, g Gang, c Cluster, rng *rand.Rand) int
}

var policies = []policy{
	{"gpu-blind (default)", func(nodes []NodeView, g Gang, _ Cluster, rng *rand.Rand) int {
		// Default NodeResourcesFit scores cpu/memory only: among nodes that pass
		// Filter, GPU-wise the choice is arbitrary.
		var fit []int
		for i, n := range nodes {
			if n.FreeGPU >= g.PerPodGPU {
				fit = append(fit, i)
			}
		}
		if len(fit) == 0 {
			return -1
		}
		return fit[rng.Intn(len(fit))]
	}},
	{"spread (LeastAllocated)", func(nodes []NodeView, g Gang, _ Cluster, _ *rand.Rand) int {
		best := -1
		for i, n := range nodes {
			if n.FreeGPU >= g.PerPodGPU && (best < 0 || n.FreeGPU > nodes[best].FreeGPU) {
				best = i
			}
		}
		return best
	}},
	{"GangTopology", func(nodes []NodeView, g Gang, c Cluster, _ *rand.Rand) int {
		return pickBest(nodes, g, c)
	}},
}

type replayResult struct {
	placed, rejected, multi, multiOneRack int
	bigPlaced, bigTotal                    int
}

func replay(p policy, seed int64) replayResult {
	rng := rand.New(rand.NewSource(seed))
	pol := rand.New(rand.NewSource(seed + 1))
	var nodes []NodeView
	for r := 0; r < 4; r++ {
		for k := 0; k < 4; k++ {
			nodes = append(nodes, NodeView{
				Name: fmt.Sprintf("r%d-n%d", r, k), Rack: fmt.Sprintf("rack-%d", r),
				Block: "block-1", TotalGPU: 8, FreeGPU: 8,
			})
		}
	}
	shapes := []struct {
		members int
		perPod  int64
	}{{1, 1}, {1, 2}, {1, 4}, {1, 8}, {2, 4}, {3, 4}, {2, 8}, {4, 8}, {4, 2}}
	type running struct {
		until int
		nodes []int
		per   int64
	}
	var live []running
	var res replayResult
	for step := 0; step < 2000; step++ {
		kept := live[:0]
		for _, j := range live {
			if j.until > step {
				kept = append(kept, j)
				continue
			}
			for _, i := range j.nodes {
				nodes[i].FreeGPU += j.per
			}
		}
		live = kept
		sh := shapes[rng.Intn(len(shapes))]
		dur := 5 + rng.Intn(40)
		g := newGang(sh.members, sh.perPod)
		var got []int
		for m := 0; m < sh.members; m++ {
			i := p.pick(nodes, g, NewCluster(nodes), pol)
			if i < 0 {
				break
			}
			nodes[i].FreeGPU -= sh.perPod
			g.PlacedRacks[nodes[i].Rack]++
			g.PlacedBlocks[nodes[i].Block]++
			g.Placed++
			got = append(got, i)
		}
		big := sh.members*int(sh.perPod) >= 16
		if big {
			res.bigTotal++
		}
		if len(got) < sh.members { // all-or-nothing: roll back
			for _, i := range got {
				nodes[i].FreeGPU += sh.perPod
			}
			res.rejected++
			continue
		}
		res.placed++
		if big {
			res.bigPlaced++
		}
		if sh.members > 1 {
			res.multi++
			if len(g.PlacedRacks) == 1 {
				res.multiOneRack++
			}
		}
		live = append(live, running{until: step + dur, nodes: got, per: sh.perPod})
	}
	return res
}

func TestReplayGangTopologyBeatsDefault(t *testing.T) {
	results := map[string]replayResult{}
	for _, p := range policies {
		r := replay(p, 42)
		results[p.name] = r
		t.Logf("%-24s placed %4d  rejected %4d  big jobs placed %3d/%3d  multi-pod gangs in one rack %5.1f%%",
			p.name, r.placed, r.rejected, r.bigPlaced, r.bigTotal, 100*float64(r.multiOneRack)/float64(r.multi))
	}
	gt := results["GangTopology"]
	for _, name := range []string{"gpu-blind (default)", "spread (LeastAllocated)"} {
		o := results[name]
		if gt.bigPlaced <= o.bigPlaced {
			t.Errorf("GangTopology should place more >=16-GPU jobs than %s: %d vs %d", name, gt.bigPlaced, o.bigPlaced)
		}
		oneRack := func(r replayResult) float64 { return float64(r.multiOneRack) / float64(r.multi) }
		if oneRack(gt) <= oneRack(o) {
			t.Errorf("GangTopology should keep more gangs in one rack than %s", name)
		}
	}
}
