// Negative control 6: 8-bit carry-select adder from gates.  The upper
// half is computed twice, with a carry-in of 0 and of 1, and the lower
// half's carry-out picks one; no ripple chain crosses the middle.
module carry_select (input wire [7:0] a, input wire [7:0] b,
                     output wire [7:0] s, output wire cout);
    wire [7:0] g = a & b, p = a ^ b;
    wire c1, c2, c3, c4, c04, c14, c24, c34, c05, c15, c25, c35;
    assign c1 = g[0];
    assign c2 = g[1] | (p[1] & c1);
    assign c3 = g[2] | (p[2] & c2);
    assign c4 = g[3] | (p[3] & c3);
    assign c04 = g[4];
    assign c14 = g[5] | (p[5] & c04);
    assign c24 = g[6] | (p[6] & c14);
    assign c34 = g[7] | (p[7] & c24);
    assign c05 = g[4] | p[4];
    assign c15 = g[5] | (p[5] & c05);
    assign c25 = g[6] | (p[6] & c15);
    assign c35 = g[7] | (p[7] & c25);
    assign s[0] = p[0];
    assign s[1] = p[1] ^ c1;
    assign s[2] = p[2] ^ c2;
    assign s[3] = p[3] ^ c3;
    assign s[4] = c4 ? (p[4] ^ 1'b1) : p[4];
    assign s[5] = c4 ? (p[5] ^ c05) : (p[5] ^ c04);
    assign s[6] = c4 ? (p[6] ^ c15) : (p[6] ^ c14);
    assign s[7] = c4 ? (p[7] ^ c25) : (p[7] ^ c24);
    assign cout = c4 ? c35 : c34;
endmodule
