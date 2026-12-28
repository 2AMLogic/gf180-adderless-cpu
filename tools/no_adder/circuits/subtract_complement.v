// Negative control 7: a - b as a + ~b + 1, the complement built from
// gates with no `-` operator anywhere.
module subtract_complement (input wire [7:0] a, input wire [7:0] b,
                            output wire [7:0] d, output wire borrow);
    wire [7:0] nb = ~b, g = a & nb, p = a ^ nb;
    wire [8:0] c;
    assign c[0] = 1'b1;
    genvar i;
    generate for (i = 0; i < 8; i = i + 1) begin : bits
        assign c[i + 1] = g[i] | (p[i] & c[i]);
        assign d[i]   = p[i] ^ c[i];
    end endgenerate
    assign borrow = ~c[8];
endmodule
