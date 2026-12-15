import cProfile, pstats, sys, os
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
import drawbench as B
B.HI[0]=True; sys.path.insert(0, os.path.join(B.STAGE,"app"))
mod,app=B._setup("czdj"); B._batch(mod,app,20)
for name in sys.argv[1:]:
    pr=cProfile.Profile(); pr.enable(); B._batch(mod,app,600); pr.disable()
    st=pstats.Stats(pr)
    print("== callers of",name); st.print_callers(name)
    print("== callees of",name); st.print_callees(name)
