       identification division.
       program-id. outer.
       procedure division.
       main-para.
           call "OUTSIDE".
           perform step-para.
           stop run.
       step-para.
           continue.
       identification division.
       program-id. inner.
       procedure division.
       main-para.
           perform step-para.
       step-para.
           goback.
       end program inner.
       end program outer.
