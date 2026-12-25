// Negative control 2: subtractor whose result bits are discarded; only the
// borrow leaves the module.  `keep` holds the difference logic in the
// netlist.  See borrow_only_pruned.v for the same thing without it.
module borrow_only (input wire [7:0] a, input wire [7:0] b, output wire borrow);
    wire [8:0] w;
    (* keep *) wire [7:0] discarded;
    assign w[0] = 1'b0;
    genvar i;
    generate for (i = 0; i < 8; i = i + 1) begin : bits
        assign discarded[i] = a[i] ^ b[i] ^ w[i];
        assign w[i+1] = (~a[i] & b[i]) | (~(a[i] ^ b[i]) & w[i]);
    end endgenerate
    assign borrow = w[8];
endmodule
