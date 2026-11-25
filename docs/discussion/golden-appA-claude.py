# Recompute Ding et al. 2024 Appendix A (n=1, q1=3, 41 ops) under the paper's formulation (2)-(8):
#   transport starts when previous op of the job completes AND the robot finished its previous transport,
#   CT = ST + TT(prev_k, k);  SP = CT;  CP = SP + TP.   (no empty robot travel, no virtual balancing job)
TT = [
 [0,0.3,0.6,0.6,0.6,0.4,0.6,0.5,0.7],
 [0.3,0,0.7,0.5,0.4,0.3,0.4,0.4,0.3],
 [0.6,0.7,0,0.3,0.6,0.3,0.5,0.6,0.3],
 [0.6,0.5,0.3,0,0.3,0.4,0.4,0.4,0.3],
 [0.6,0.4,0.6,0.3,0,0.7,0.5,0.3,0.3],
 [0.4,0.3,0.3,0.4,0.7,0,0.5,0.5,0.3],
 [0.6,0.4,0.5,0.4,0.5,0.5,0,0.6,0.3],
 [0.5,0.4,0.6,0.4,0.3,0.5,0.6,0,0.7],
 [0.7,0.3,0.3,0.3,0.3,0.3,0.3,0.7,0]]
# (j, k, TP, CP_reported) from Table A.2
ops = [(1,1,1.8,2.1),(2,2,3.3,6.1),(3,0,0,6.7),(4,3,0.1,7.4),(5,0,0,8),(6,3,0.1,8.7),(7,0,0,9.3),(8,3,0.1,10),
(9,0,0,10.6),(10,2,0.5,11.7),(11,1,3,15.4),(12,0,0,15.7),(13,8,15,33.5),(14,0,0,35.6),(15,1,1.8,37.7),(16,0,0,38),
(17,4,0.2,38.8),(18,0,0,39.4),(19,4,0.2,40.2),(20,0,0,40.8),(21,4,0.2,41.6),(22,0,0,42.2),(23,2,1.1,43.9),(24,0,0,44.5),
(25,5,3.2,48.1),(26,4,0.2,49),(27,5,3.2,52.9),(28,4,0.2,53.8),(29,5,3.2,57.7),(30,0,0,58.1),(31,6,5,63.7),(32,1,1.2,65.3),
(33,0,0,65.6),(34,7,5,71.1),(35,0,0,71.6),(36,1,0.6,72.5),(37,0,0,72.8),(38,4,0.2,73.6),(39,0,0,74.2),(40,1,1.2,75.7),(41,0,0,76)]
prev_k, prev_cp = 0, 0.0
drift = 0.0
for j,k,tp,cp_rep in ops:
    # model: start from the reported previous CP so a single anomaly does not cascade
    st = prev_cp; tt = TT[prev_k][k]; cp = round(st + tt + tp, 2)
    gap = round(cp_rep - cp, 2)
    flag = "" if abs(gap) < 1e-9 else f"   <-- reported {cp_rep}, gap {gap:+} (= {gap/0.1:.0f} x 0.1 min)"
    print(f"j={j:2d} M{prev_k}->M{k} TT={tt:.1f} TP={tp:<4} CP_model={cp:<6}{flag}")
    prev_k, prev_cp = k, cp_rep
